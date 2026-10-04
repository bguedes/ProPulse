"""The Ensemble runs store: ``ensemble_runs``, ``ensemble_candidates`` (story 4.3).

:class:`StoreEnsembleRuns` implements :class:`propulse.ports.ensemble.EnsembleRunRepository` on
the domain unit of work. Rows are append-only (migration ``0027`` triggers). A run and its
candidate rows are written in one ``BEGIN IMMEDIATE`` unit of work. An Offer's latest run is its
latest ``created_at``, then its highest id (UUIDv7, so the last written). A survivor's CV is
stored as JSON in the encrypted database file, as the adaptations are; what is read back is
exactly what was written, and a row that does not hold what was written (an unknown factual
preservation, say) is refused as a ``StoreError``.
"""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import ForeignKey, Integer, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    FACTUAL_ENFORCED,
    EnsembleAdapter,
    FactualPreservation,
    GateFailure,
    RunStatus,
)
from propulse.domain.ensemble_record import (
    CandidateOutcome,
    CandidateRecord,
    EnsembleRecord,
    NewEnsembleRecord,
)
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.ensemble import EnsembleRunRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the Ensemble runs"
_WRITE_FAILED: Final = "the store failed to record the Ensemble run"
_ROW_INVALID: Final = "an ensemble_runs row could not be read back"
_FAILURES: Final = TypeAdapter(tuple[GateFailure, ...])
_KEYWORDS: Final = TypeAdapter(tuple[str, ...])
_ORDER: Final = TypeAdapter(tuple[EnsembleAdapter, ...])
_ADAPTER_ORDER: Final = {adapter.value: index for index, adapter in enumerate(EnsembleAdapter)}


class EnsembleRunRow(StoreBase):
    """One ``ensemble_runs`` row."""

    __tablename__ = "ensemble_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    run_key: Mapped[str] = mapped_column(Text)
    config_version: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    winner: Mapped[str | None] = mapped_column(Text, nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge_failure: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge_duration_ms: Mapped[int] = mapped_column(Integer)
    judge_order: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


class EnsembleCandidateRow(StoreBase):
    """One ``ensemble_candidates`` row."""

    __tablename__ = "ensemble_candidates"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    run_id: Mapped[str] = mapped_column(Text, ForeignKey("ensemble_runs.id"))
    adapter: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    cv_document: Mapped[str | None] = mapped_column(Text, nullable=True)
    keyword_recall: Mapped[int | None] = mapped_column(Integer, nullable=True)
    narrative_coherence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tone_alignment: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_header_regularity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    factual_preservation: Mapped[str | None] = mapped_column(Text, nullable=True)
    verdict: Mapped[str | None] = mapped_column(Text, nullable=True)
    gate_failures: Mapped[str] = mapped_column(Text)
    drop_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    missing_keywords: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[int] = mapped_column(Integer)
    gate_duration_ms: Mapped[int] = mapped_column(Integer)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _candidate_row(run_id: str, row: CandidateRecord) -> EnsembleCandidateRow:
    return EnsembleCandidateRow(
        id=str(uuid7()),
        run_id=run_id,
        adapter=row.adapter.value,
        outcome=row.outcome.value,
        cv_document=None if row.cv is None else row.cv.model_dump_json(),
        keyword_recall=row.keyword_recall,
        narrative_coherence=row.narrative_coherence,
        tone_alignment=row.tone_alignment,
        section_header_regularity=row.section_header_regularity,
        factual_preservation=row.factual_preservation,
        verdict=row.verdict,
        gate_failures=_FAILURES.dump_json(row.failures).decode(),
        drop_reason=row.drop_reason,
        missing_keywords=json.dumps(list(row.missing_keywords), ensure_ascii=False),
        duration_ms=row.duration_ms,
        gate_duration_ms=row.gate_duration_ms,
    )


def _factual(value: str | None) -> FactualPreservation | None:
    """The stored factual preservation: ``enforced`` or nothing; anything else is refused."""
    if value is None:
        return None
    if value != FACTUAL_ENFORCED:
        raise ValueError("an unknown factual preservation")
    return FACTUAL_ENFORCED


def _to_candidate(row: EnsembleCandidateRow) -> CandidateRecord:
    return CandidateRecord(
        adapter=EnsembleAdapter(row.adapter),
        outcome=CandidateOutcome(row.outcome),
        cv=None if row.cv_document is None else CvDocument.model_validate_json(row.cv_document),
        keyword_recall=row.keyword_recall,
        narrative_coherence=row.narrative_coherence,
        tone_alignment=row.tone_alignment,
        section_header_regularity=row.section_header_regularity,
        factual_preservation=_factual(row.factual_preservation),
        verdict=row.verdict,
        failures=_FAILURES.validate_json(row.gate_failures),
        drop_reason=row.drop_reason,
        missing_keywords=_KEYWORDS.validate_json(row.missing_keywords),
        duration_ms=row.duration_ms,
        gate_duration_ms=row.gate_duration_ms,
    )


def to_record(row: EnsembleRunRow, candidates: Sequence[EnsembleCandidateRow]) -> EnsembleRecord:
    """Rebuild the stored run from ``row`` and its candidate rows, in adapter order.

    Raises:
        StoreError: The rows do not hold a valid run. The message names no content.
    """
    ordered = sorted(candidates, key=lambda item: _ADAPTER_ORDER.get(item.adapter, -1))
    try:
        return EnsembleRecord(
            id=UUID(row.id),
            offer_id=UUID(row.offer_id),
            run_key=row.run_key,
            config_version=row.config_version,
            status=RunStatus(row.status),
            reason=row.reason,
            winner=None if row.winner is None else EnsembleAdapter(row.winner),
            rationale=row.rationale,
            judge_failure=row.judge_failure,
            judge_duration_ms=row.judge_duration_ms,
            judge_order=_ORDER.validate_json(row.judge_order),
            created_at=row.created_at,
            candidates=tuple(_to_candidate(item) for item in ordered),
        )
    except (ValueError, ValidationError) as err:
        raise StoreError(_ROW_INVALID) from err


class StoreEnsembleRuns:
    """Appends Ensemble runs with their candidates and reads them back."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, record: NewEnsembleRecord) -> EnsembleRecord:
        """Append ``record`` and its candidate rows in one unit of work (see the port)."""
        run_id = str(uuid7())
        row = EnsembleRunRow(
            id=run_id,
            offer_id=str(record.offer_id),
            run_key=record.run_key,
            config_version=record.config_version,
            status=record.status.value,
            reason=record.reason,
            winner=None if record.winner is None else record.winner.value,
            rationale=record.rationale,
            judge_failure=record.judge_failure,
            judge_duration_ms=record.judge_duration_ms,
            judge_order=_ORDER.dump_json(record.judge_order).decode(),
            created_at=format_timestamp(self._clock()),
        )
        rows = tuple(_candidate_row(run_id, candidate) for candidate in record.candidates)
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()  # the run before the candidates that reference it
                uow.session.add_all(rows)
                uow.session.flush()
                stored = to_record(row, rows)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_for_offer(self, offer_id: UUID) -> EnsembleRecord | None:
        """The Offer's last stored run with its candidates, or ``None`` (see the port)."""
        latest = (
            select(EnsembleRunRow)
            .where(EnsembleRunRow.offer_id == str(offer_id))
            .order_by(EnsembleRunRow.created_at.desc(), EnsembleRunRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(latest).first()
                if row is None:
                    return None
                candidates = uow.session.scalars(
                    select(EnsembleCandidateRow).where(EnsembleCandidateRow.run_id == row.id)
                ).all()
                return to_record(row, candidates)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_ENSEMBLE_RUNS_PORT: Final[type[EnsembleRunRepository]] = StoreEnsembleRuns
