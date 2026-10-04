"""The Ensemble overrides store: ``ensemble_overrides`` (story 4.5).

:class:`StoreEnsembleOverrides` implements
:class:`propulse.ports.ensemble.EnsembleOverrideRepository` on the domain unit of work. Rows are
append-only (migration ``0029`` triggers): one per choice Bruno made among a run's kept
candidates. An override and the adaptation adopting it are appended in one ``BEGIN IMMEDIATE``
unit of work, so neither is ever stored without the other; the caller's check (the run is still
the latest, the inputs unchanged) runs inside it, before the writes, and the adoption is checked
against the override there too. A run's latest override is its highest id (UUIDv7, so the last
written), which the ``(ensemble_run_id, id)`` index serves.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ForeignKey, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.adaptations import adaptation_row, to_adaptation
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.adaptation import Adaptation, NewAdaptation
from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.ensemble_override import EnsembleOverride, NewEnsembleOverride
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.ensemble import EnsembleOverrideRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the Ensemble overrides"
_WRITE_FAILED: Final = "the store failed to record the Ensemble override"
_ROW_INVALID: Final = "an ensemble_overrides row could not be read back"
_MISMATCH: Final = "the adoption does not match the override it adopts"


class EnsembleOverrideRow(StoreBase):
    """One ``ensemble_overrides`` row."""

    __tablename__ = "ensemble_overrides"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    application_id: Mapped[str] = mapped_column(Text, ForeignKey("applications.id"))
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    ensemble_run_id: Mapped[str] = mapped_column(Text, ForeignKey("ensemble_runs.id"))
    from_adapter: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_adapter: Mapped[str] = mapped_column(Text)
    adaptation_run_key: Mapped[str] = mapped_column(Text)
    chosen_at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_override(row: EnsembleOverrideRow) -> EnsembleOverride:
    """Rebuild the stored override from ``row``.

    Raises:
        StoreError: The row does not hold a valid override. The message names no content.
    """
    try:
        return EnsembleOverride(
            id=UUID(row.id),
            application_id=UUID(row.application_id),
            offer_id=UUID(row.offer_id),
            ensemble_run_id=UUID(row.ensemble_run_id),
            from_adapter=None if row.from_adapter is None else EnsembleAdapter(row.from_adapter),
            to_adapter=EnsembleAdapter(row.to_adapter),
            adaptation_run_key=row.adaptation_run_key,
            chosen_at=row.chosen_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def matches(override: NewEnsembleOverride, adoption: NewAdaptation) -> bool:
    """Whether ``adoption`` adopts ``override``: its run, Offer, adapter, key and flags.

    It is marked overridden exactly when the override overrules a Judge's winner (a Judge's
    pick, different from the adapter chosen), and unjudged exactly when the run had none.
    """
    return (
        adoption.adopted
        and adoption.run_key == override.adaptation_run_key
        and adoption.offer_id == override.offer_id
        and adoption.ensemble_run_id == override.ensemble_run_id
        and adoption.ensemble_winner == override.to_adapter.value
        and adoption.ensemble_overridden == override.overrules
        and adoption.ensemble_unjudged == override.unjudged
    )


class StoreEnsembleOverrides:
    """Appends Bruno's overrides with their adoptions, and reads a run's latest."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``chosen_at`` and the adaptation's
                ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(
        self,
        override: NewEnsembleOverride,
        adoption: NewAdaptation,
        *,
        verify: Callable[[], None],
    ) -> tuple[EnsembleOverride, Adaptation]:
        """Append ``override`` and the adaptation adopting it in one unit of work (see the port)."""
        if not matches(override, adoption):
            raise StoreError(_MISMATCH)
        now = format_timestamp(self._clock())
        row = EnsembleOverrideRow(
            id=str(uuid7()),
            application_id=str(override.application_id),
            offer_id=str(override.offer_id),
            ensemble_run_id=str(override.ensemble_run_id),
            from_adapter=None if override.from_adapter is None else override.from_adapter.value,
            to_adapter=override.to_adapter.value,
            adaptation_run_key=override.adaptation_run_key,
            chosen_at=now,
        )
        adopted = adaptation_row(adoption, now)
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                verify()  # under the write lock: nothing it checks can change until commit
                uow.session.add(row)
                uow.session.add(adopted)
                uow.session.flush()
                stored = (to_override(row), to_adaptation(adopted))
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_for_run(self, run_id: UUID) -> EnsembleOverride | None:
        """The run's last override, or ``None`` (see the port)."""
        latest = (
            select(EnsembleOverrideRow)
            .where(EnsembleOverrideRow.ensemble_run_id == str(run_id))
            .order_by(EnsembleOverrideRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(latest).first()
                return None if row is None else to_override(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_ENSEMBLE_OVERRIDES_PORT: Final[type[EnsembleOverrideRepository]] = StoreEnsembleOverrides
