"""The adaptations store: ``adaptations`` (story 3.1) and ``adaptation_rejections`` (3.4).

:class:`StoreAdaptations` implements :class:`propulse.ports.adaptation.AdaptationRepository` on
the domain unit of work. Rows are append-only (migration ``0009`` triggers), one per adaptation
run. An Offer's latest row, by creation time then id, is its current adaptation. Its tone flags
(story 3.5, migration ``0017``) and its missing keywords (story 3.6, migration ``0018``) are
JSON lists. Its source, and for an adopted Ensemble winner its run id and winning adapter, are
columns of migration ``0028`` (story 4.3b); whether Bruno chose it, over the Judge's winner or
without one, are columns of migration ``0029`` (story 4.5). :func:`adaptation_row` builds a
row, so another store can append an adaptation in its own unit of work (the override's).

:class:`StoreRejections` implements :class:`propulse.ports.adaptation.RejectionRepository`: one
append-only row (migration ``0016`` triggers) per run whose every attempt failed a blocking
gate, claims or language (its ``detected_language``, migration ``0018``). Nothing that exports
reads it.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.append_only import (
    ADAPTATION_OVERRIDDEN_CHECK,
    ADAPTATION_SOURCE_CHECK,
    ADAPTATION_UNJUDGED_CHECK,
    ADAPTATION_WINNER_CHECK,
)
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.adaptation import Adaptation, NewAdaptation, NewRejection, Rejection
from propulse.domain.claim_diff import Finding
from propulse.domain.claims import Claim
from propulse.domain.cv import CvDocument
from propulse.domain.ids import uuid7
from propulse.domain.tone import ToneViolation
from propulse.observability import format_timestamp
from propulse.ports.adaptation import AdaptationRepository, RejectionRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the adaptations"
_WRITE_FAILED: Final = "the store failed to write the adaptation"
_ROW_INVALID: Final = "an adaptations row could not be read back"
_REJECTIONS_READ_FAILED: Final = "the store failed to read the adaptation rejections"
_REJECTION_WRITE_FAILED: Final = "the store failed to write the adaptation rejection"
_REJECTION_INVALID: Final = "an adaptation_rejections row could not be read back"
_FINDINGS: Final = TypeAdapter(tuple[Finding, ...])
_DROPS: Final = TypeAdapter(tuple[Claim, ...])
_TONE: Final = TypeAdapter(tuple[ToneViolation, ...])
_KEYWORDS: Final = TypeAdapter(tuple[str, ...])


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
    tone_violations: Mapped[str] = mapped_column(Text, default="[]")
    missing_keywords: Mapped[str] = mapped_column(Text, default="[]")
    source: Mapped[str] = mapped_column(
        Text, CheckConstraint(ADAPTATION_SOURCE_CHECK), default="baseline"
    )
    ensemble_run_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    ensemble_winner: Mapped[str | None] = mapped_column(
        Text, CheckConstraint(ADAPTATION_WINNER_CHECK), nullable=True
    )
    ensemble_overridden: Mapped[bool] = mapped_column(
        Boolean(create_constraint=False),
        CheckConstraint(ADAPTATION_OVERRIDDEN_CHECK),
        default=False,
    )
    ensemble_unjudged: Mapped[bool] = mapped_column(
        Boolean(create_constraint=False),
        CheckConstraint(ADAPTATION_UNJUDGED_CHECK),
        default=False,
    )


class RejectionRow(StoreBase):
    """One ``adaptation_rejections`` row; the documents are JSON text."""

    __tablename__ = "adaptation_rejections"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    run_key: Mapped[str] = mapped_column(Text, unique=True)
    cache_key: Mapped[str] = mapped_column(Text)
    cv_document: Mapped[str] = mapped_column(Text)
    findings: Mapped[str] = mapped_column(Text)
    drops: Mapped[str] = mapped_column(Text)
    target_language: Mapped[str] = mapped_column(Text)
    cv_version: Mapped[int] = mapped_column(Integer)
    prompt_version: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)
    detected_language: Mapped[str | None] = mapped_column(Text, nullable=True)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def optional_id(value: UUID | None) -> str | None:
    """``value`` as stored: its text, or ``NULL``."""
    return None if value is None else str(value)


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
            tone_violations=_TONE.validate_json(row.tone_violations),
            missing_keywords=_KEYWORDS.validate_json(row.missing_keywords),
            source=row.source,  # validated by the model
            ensemble_run_id=None if row.ensemble_run_id is None else UUID(row.ensemble_run_id),
            ensemble_winner=row.ensemble_winner,  # validated by the model
            ensemble_overridden=bool(row.ensemble_overridden),
            ensemble_unjudged=bool(row.ensemble_unjudged),
            created_at=row.created_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def adaptation_row(adaptation: NewAdaptation, created_at: str) -> AdaptationRow:
    """The row appending ``adaptation``, dated ``created_at``, under a fresh id."""
    return AdaptationRow(
        id=str(uuid7()),
        offer_id=str(adaptation.offer_id),
        run_key=adaptation.run_key,
        cache_key=adaptation.cache_key,
        cv_document=adaptation.cv_document.model_dump_json(),
        target_language=adaptation.target_language,
        cv_version=adaptation.cv_version,
        prompt_version=adaptation.prompt_version,
        tone_violations=_json_list(adaptation.tone_violations),
        missing_keywords=_KEYWORDS.dump_json(adaptation.missing_keywords).decode("utf-8"),
        source=adaptation.source,
        ensemble_run_id=optional_id(adaptation.ensemble_run_id),
        ensemble_winner=adaptation.ensemble_winner,
        ensemble_overridden=adaptation.ensemble_overridden,
        ensemble_unjudged=adaptation.ensemble_unjudged,
        created_at=created_at,
    )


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
        row = adaptation_row(adaptation, format_timestamp(self._clock()))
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


def to_rejection(row: RejectionRow) -> Rejection:
    """Rebuild the stored rejection from ``row``.

    Raises:
        StoreError: The row does not hold a valid rejection. The message names no content.
    """
    try:
        return Rejection(
            run_key=row.run_key,
            cache_key=row.cache_key,
            offer_id=UUID(row.offer_id),
            cv_document=CvDocument.model_validate_json(row.cv_document),
            findings=_FINDINGS.validate_json(row.findings),
            drops=_DROPS.validate_json(row.drops),
            target_language=row.target_language,  # validated by the model
            cv_version=row.cv_version,
            prompt_version=row.prompt_version,
            detected_language=row.detected_language,  # validated by the model
            created_at=row.created_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_REJECTION_INVALID) from err


def _json_list(items: tuple[BaseModel, ...]) -> str:
    return "[" + ",".join(item.model_dump_json() for item in items) + "]"


class StoreRejections:
    """Appends rejected adaptation runs and reads the latest under a cache key."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, rejection: NewRejection) -> Rejection:
        """Append ``rejection``, dated now.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, a run key already stored included; nothing was
                written.
        """
        row = RejectionRow(
            id=str(uuid7()),
            offer_id=str(rejection.offer_id),
            run_key=rejection.run_key,
            cache_key=rejection.cache_key,
            cv_document=rejection.cv_document.model_dump_json(),
            findings=_json_list(rejection.findings),
            drops=_json_list(rejection.drops),
            target_language=rejection.target_language,
            cv_version=rejection.cv_version,
            prompt_version=rejection.prompt_version,
            detected_language=rejection.detected_language,
            created_at=format_timestamp(self._clock()),
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_rejection(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_REJECTION_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_REJECTION_WRITE_FAILED) from err

    def latest_cached(self, cache_key: str) -> Rejection | None:
        """The latest rejection whose cache key is ``cache_key``, or ``None``."""
        newest = (
            select(RejectionRow)
            .where(RejectionRow.cache_key == cache_key)
            .order_by(RejectionRow.created_at.desc(), RejectionRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(newest).first()
                return None if row is None else to_rejection(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_REJECTIONS_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_REJECTIONS_READ_FAILED) from err


# mypy --strict checks here that the stores satisfy the ports.
_ADAPTATIONS_PORT: Final[type[AdaptationRepository]] = StoreAdaptations
_REJECTIONS_PORT: Final[type[RejectionRepository]] = StoreRejections
