"""The adaptations store: ``adaptations`` (story 3.1).

:class:`StoreAdaptations` implements :class:`propulse.ports.adaptation.AdaptationRepository` on
the domain unit of work. Rows are append-only (migration ``0009`` triggers), one per adaptation
run. An Offer's latest row, by creation time then id, is its current adaptation.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ForeignKey, Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.adaptation import Adaptation, NewAdaptation
from propulse.domain.cv import CvDocument
from propulse.domain.ids import uuid7
from propulse.domain.offers import TargetLanguage
from propulse.observability import format_timestamp
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the adaptations"
_WRITE_FAILED: Final = "the store failed to write the adaptation"
_ROW_INVALID: Final = "an adaptations row could not be read back"


class AdaptationRow(StoreBase):
    """One ``adaptations`` row."""

    __tablename__ = "adaptations"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    run_key: Mapped[str] = mapped_column(Text, unique=True)
    cache_key: Mapped[str] = mapped_column(Text)
    cv_document: Mapped[str] = mapped_column(Text)
    target_language: Mapped[str] = mapped_column(Text)
    cv_version: Mapped[int] = mapped_column(Integer)
    prompt_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_adaptation(row: AdaptationRow) -> Adaptation:
    """Rebuild the stored adaptation from ``row``.

    Raises:
        StoreError: The row does not hold a valid adaptation. The message names no content.
    """
    try:
        return Adaptation(
            run_key=row.run_key,
            cache_key=row.cache_key,
            offer_id=UUID(row.offer_id),
            cv_document=CvDocument.model_validate_json(row.cv_document),
            target_language=row.target_language,  # validated by the model
            cv_version=row.cv_version,
            prompt_version=row.prompt_version,
            created_at=row.created_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


class StoreAdaptations:
    """Appends adaptation runs and reads each Offer's latest."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, adaptation: NewAdaptation) -> Adaptation:
        """Append ``adaptation``, dated now.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, a run key already stored included; nothing was
                written.
        """
        row = AdaptationRow(
            id=str(uuid7()),
            offer_id=str(adaptation.offer_id),
            run_key=adaptation.run_key,
            cache_key=adaptation.cache_key,
            cv_document=adaptation.cv_document.model_dump_json(),
            target_language=adaptation.target_language,
            cv_version=adaptation.cv_version,
            prompt_version=adaptation.prompt_version,
            created_at=format_timestamp(self._clock()),
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_adaptation(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_cached(self, cache_key: str) -> Adaptation | None:
        """The latest row whose cache key is ``cache_key``, or ``None``."""
        return self._latest(select(AdaptationRow).where(AdaptationRow.cache_key == cache_key))

    def current(self, offer_id: UUID) -> Adaptation | None:
        """The Offer's latest row, or ``None``."""
        return self._latest(select(AdaptationRow).where(AdaptationRow.offer_id == str(offer_id)))

    def latest_matching(
        self, offer_id: UUID, *, cv_version: int, target_language: TargetLanguage
    ) -> Adaptation | None:
        """The Offer's latest row built from ``cv_version`` in ``target_language``, or ``None``."""
        return self._latest(
            select(AdaptationRow).where(
                AdaptationRow.offer_id == str(offer_id),
                AdaptationRow.cv_version == cv_version,
                AdaptationRow.target_language == target_language,
            )
        )

    def _latest(self, statement: Select[tuple[AdaptationRow]]) -> Adaptation | None:
        newest = statement.order_by(AdaptationRow.created_at.desc(), AdaptationRow.id.desc()).limit(
            1
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(newest).first()
                return None if row is None else to_adaptation(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_ADAPTATIONS_PORT: Final[type[AdaptationRepository]] = StoreAdaptations
