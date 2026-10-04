"""The Ensemble fallbacks store: ``ensemble_fallbacks`` (story 4.3b).

:class:`StoreEnsembleFallbacks` implements
:class:`propulse.ports.ensemble.EnsembleFallbackRepository` on the domain unit of work. Rows are
append-only (migration ``0028`` triggers): one per generation that kept the baseline adaptation
because the Ensemble gave no CV. The latest fallback against an adaptation is its highest id
(UUIDv7, so the last written), which the ``(adaptation_run_key, id)`` index serves.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import CheckConstraint, ForeignKey, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.adaptations import optional_id
from propulse.adapters.store.append_only import ENSEMBLE_FALLBACK_REASON_CHECK
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ensemble_adoption import EnsembleFallback, NewEnsembleFallback
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.ensemble import EnsembleFallbackRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the Ensemble fallbacks"
_WRITE_FAILED: Final = "the store failed to record the Ensemble fallback"
_ROW_INVALID: Final = "an ensemble_fallbacks row could not be read back"


class EnsembleFallbackRow(StoreBase):
    """One ``ensemble_fallbacks`` row."""

    __tablename__ = "ensemble_fallbacks"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    adaptation_run_key: Mapped[str] = mapped_column(Text)
    ensemble_run_id: Mapped[str | None] = mapped_column(
        Text, ForeignKey("ensemble_runs.id"), nullable=True
    )
    reason: Mapped[str] = mapped_column(Text, CheckConstraint(ENSEMBLE_FALLBACK_REASON_CHECK))
    created_at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_fallback(row: EnsembleFallbackRow) -> EnsembleFallback:
    """Rebuild the stored fallback from ``row``.

    Raises:
        StoreError: The row does not hold a valid fallback. The message names no content.
    """
    try:
        return EnsembleFallback(
            id=UUID(row.id),
            offer_id=UUID(row.offer_id),
            adaptation_run_key=row.adaptation_run_key,
            ensemble_run_id=None if row.ensemble_run_id is None else UUID(row.ensemble_run_id),
            reason=row.reason,
            created_at=row.created_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


class StoreEnsembleFallbacks:
    """Appends Ensemble fallbacks and reads the latest against an adaptation."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, fallback: NewEnsembleFallback) -> EnsembleFallback:
        """Append ``fallback``, dated now (see the port)."""
        row = EnsembleFallbackRow(
            id=str(uuid7()),
            offer_id=str(fallback.offer_id),
            adaptation_run_key=fallback.adaptation_run_key,
            ensemble_run_id=optional_id(fallback.ensemble_run_id),
            reason=fallback.reason,
            created_at=format_timestamp(self._clock()),
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_fallback(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_for(self, adaptation_run_key: str) -> EnsembleFallback | None:
        """The last fallback against ``adaptation_run_key``, or ``None`` (see the port)."""
        latest = (
            select(EnsembleFallbackRow)
            .where(EnsembleFallbackRow.adaptation_run_key == adaptation_run_key)
            .order_by(EnsembleFallbackRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(latest).first()
                return None if row is None else to_fallback(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_ENSEMBLE_FALLBACKS_PORT: Final[type[EnsembleFallbackRepository]] = StoreEnsembleFallbacks
