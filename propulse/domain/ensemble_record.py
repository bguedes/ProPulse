"""An Ensemble run as it is stored: appended once, read back for display, never recomputed.

Story 4.3 persists every run: its status and reason, the Judge's winner and rationale, and one
row per adapter, ``kept``, ``discarded`` or ``dropped``. A kept row carries the survivor's CV,
its four scores (the Judge's keyword recall, narrative coherence and tone alignment, and the
computed section-header regularity), its factual preservation, always ``enforced``, and the
Judge's verdict. What is displayed later is these rows, as written: :func:`record_of` is the
only place a score is computed, once, before the run is stored.
"""

from enum import StrEnum, unique
from typing import Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    FACTUAL_ENFORCED,
    MAX_RATIONALE_LENGTH,
    MAX_REASON_LENGTH,
    MAX_VERDICT_LENGTH,
    NORMAL_SURVIVORS,
    SCORE_MAX,
    SCORE_MIN,
    EnsembleAdapter,
    EnsembleRun,
    FactualPreservation,
    GatedCandidate,
    GateFailure,
    RunStatus,
    section_header_regularity,
)

JUDGED_SCORES: Final = ("keyword_recall", "narrative_coherence", "tone_alignment")
"""The three criteria the Judge scores."""
MAX_RUN_REASON_LENGTH: Final = 600
"""The longest stored run reason, in characters: the Judge's failure and three adapters'."""


@unique
class CandidateOutcome(StrEnum):
    """What became of an adapter's candidate in a run."""

    KEPT = "kept"
    DISCARDED = "discarded"
    DROPPED = "dropped"


class CandidateRecord(BaseModel):
    """One adapter's row of a stored run.

    Attributes:
        adapter: The adapter.
        outcome: ``kept``, ``discarded`` or ``dropped``.
        cv: The survivor's CV; ``None`` unless kept.
        keyword_recall: The Judge's score, 0 to 100; ``None`` unless kept and judged.
        narrative_coherence: Likewise.
        tone_alignment: Likewise.
        section_header_regularity: The computed score, 0 to 100; ``None`` unless kept.
        factual_preservation: ``enforced`` for a survivor; ``None`` otherwise.
        verdict: The Judge's one-line verdict; ``None`` unless kept and judged.
        failures: The gates that discarded it, with their rule codes; empty unless discarded.
        drop_reason: Why its node was dropped; ``None`` unless dropped.
        missing_keywords: The Offer keywords a survivor misses: flagged only.
        duration_ms: How long its adapter node ran, in milliseconds.
        gate_duration_ms: How long its gate node ran, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    outcome: CandidateOutcome
    cv: CvDocument | None = None
    keyword_recall: int | None = Field(default=None, ge=SCORE_MIN, le=SCORE_MAX)
    narrative_coherence: int | None = Field(default=None, ge=SCORE_MIN, le=SCORE_MAX)
    tone_alignment: int | None = Field(default=None, ge=SCORE_MIN, le=SCORE_MAX)
    section_header_regularity: int | None = Field(default=None, ge=SCORE_MIN, le=SCORE_MAX)
    factual_preservation: FactualPreservation | None = None
    verdict: str | None = Field(default=None, min_length=1, max_length=MAX_VERDICT_LENGTH)
    failures: tuple[GateFailure, ...] = ()
    drop_reason: str | None = Field(default=None, min_length=1, max_length=MAX_REASON_LENGTH)
    missing_keywords: tuple[str, ...] = ()
    duration_ms: int = Field(default=0, ge=0)
    gate_duration_ms: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _fits_its_outcome(self) -> Self:
        kept = self.outcome is CandidateOutcome.KEPT
        judged = (self.keyword_recall, self.narrative_coherence, self.tone_alignment, self.verdict)
        if kept != (self.cv is not None) or kept != (self.factual_preservation is not None):
            raise ValueError("only a kept candidate carries a CV and its factual preservation")
        if kept != (self.section_header_regularity is not None):
            raise ValueError("only a kept candidate carries its section-header regularity")
        if any(value is not None for value in judged) and (
            not kept or any(value is None for value in judged)
        ):
            raise ValueError(
                "a kept candidate carries all three Judge scores and a verdict, or none"
            )
        if (self.outcome is CandidateOutcome.DISCARDED) != bool(self.failures):
            raise ValueError("only a discarded candidate carries its gate failures")
        if (self.outcome is CandidateOutcome.DROPPED) != (self.drop_reason is not None):
            raise ValueError("only a dropped candidate carries its drop reason")
        return self

    @property
    def judged(self) -> bool:
        """Whether the Judge scored it."""
        return self.verdict is not None


class NewEnsembleRecord(BaseModel):
    """A run to append.

    Attributes:
        offer_id: The Offer it ran on.
        run_key: The whole run's key (stage ``ensemble``).
        config_version: The Ensemble's configuration version.
        status: The run's status.
        reason: Why it is not ``ok``, at most :data:`MAX_RUN_REASON_LENGTH` characters;
            ``None`` exactly when it is.
        winner: The Judge's pick, a kept candidate; ``None`` without one.
        rationale: The Judge's one-line rationale; ``None`` without a winner.
        judge_failure: Why the Judge gave no decision; set exactly when the status is
            ``judge_unavailable``.
        judge_duration_ms: How long the Judge node ran, in milliseconds.
        judge_order: The order the survivors were shown to the Judge; empty when it was not
            called.
        candidates: One row per adapter that ran, in adapter order.

    The status agrees with the rows: ``ok`` has two kept rows or more and a winner,
    ``degraded`` exactly one kept row and it wins, ``no_survivor`` none and no winner,
    ``judge_unavailable`` at least one and no winner.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer_id: UUID
    run_key: str = Field(min_length=1)
    config_version: str = Field(min_length=1)
    status: RunStatus
    reason: str | None = Field(default=None, min_length=1, max_length=MAX_RUN_REASON_LENGTH)
    winner: EnsembleAdapter | None = None
    rationale: str | None = Field(default=None, min_length=1, max_length=MAX_RATIONALE_LENGTH)
    judge_failure: str | None = Field(default=None, min_length=1, max_length=MAX_REASON_LENGTH)
    judge_duration_ms: int = Field(default=0, ge=0)
    judge_order: tuple[EnsembleAdapter, ...] = ()
    candidates: tuple[CandidateRecord, ...] = ()

    @model_validator(mode="after")
    def _winner_is_kept(self) -> Self:
        adapters = [row.adapter for row in self.candidates]
        if len(adapters) != len(set(adapters)):
            raise ValueError("an adapter appears more than once in a stored run")
        kept = {row.adapter for row in self.candidates if row.outcome is CandidateOutcome.KEPT}
        if self.winner is not None and self.winner not in kept:
            raise ValueError("the winner is a kept candidate")
        if (self.winner is None) != (self.rationale is None):
            raise ValueError("a winner comes with its rationale, and only a winner")
        if self.judge_order and sorted(self.judge_order) != sorted(kept):
            raise ValueError("the Judge was shown exactly the kept candidates")
        return self

    @model_validator(mode="after")
    def _status_fits_the_rows(self) -> Self:
        kept = sum(row.outcome is CandidateOutcome.KEPT for row in self.candidates)
        status, won = self.status, self.winner is not None
        fits = {
            RunStatus.OK: kept >= NORMAL_SURVIVORS and won,
            RunStatus.DEGRADED: kept == 1 and won,
            RunStatus.NO_SURVIVOR: kept == 0 and not won,
            RunStatus.JUDGE_UNAVAILABLE: kept >= 1 and not won,
        }[status]
        if not fits:
            raise ValueError(f"a {status.value} run cannot hold {kept} kept rows, winner {won}")
        if (self.reason is None) != (status is RunStatus.OK):
            raise ValueError("a reason is given exactly when the run is not ok")
        if (self.judge_failure is not None) != (status is RunStatus.JUDGE_UNAVAILABLE):
            raise ValueError("a Judge failure is given exactly when the Judge is unavailable")
        return self

    def candidate(self, adapter: EnsembleAdapter) -> CandidateRecord | None:
        """The adapter's row, or ``None`` when it did not run."""
        return next((row for row in self.candidates if row.adapter is adapter), None)


class EnsembleRecord(NewEnsembleRecord):
    """A stored run.

    Attributes:
        id: Its id (UUIDv7, so the latest is the highest).
        created_at: When it was stored, UTC, ISO 8601.
    """

    id: UUID
    created_at: str


def _kept(survivor: GatedCandidate, run: EnsembleRun) -> CandidateRecord:
    line = None if run.decision is None else run.decision.scoreline(survivor.adapter)
    return CandidateRecord(
        adapter=survivor.adapter,
        outcome=CandidateOutcome.KEPT,
        cv=survivor.cv,
        keyword_recall=None if line is None else line.keyword_recall,
        narrative_coherence=None if line is None else line.narrative_coherence,
        tone_alignment=None if line is None else line.tone_alignment,
        section_header_regularity=section_header_regularity(survivor.cv),
        factual_preservation=FACTUAL_ENFORCED,
        verdict=None if line is None else line.verdict,
        missing_keywords=survivor.missing_keywords,
        duration_ms=survivor.duration_ms,
        gate_duration_ms=survivor.gate_duration_ms,
    )


def candidate_records(run: EnsembleRun) -> tuple[CandidateRecord, ...]:
    """One row per adapter that ran, in adapter order: scores computed here, once."""
    kept = {item.adapter: item for item in run.survivors}
    discarded = {item.adapter: item for item in run.discarded}
    dropped = {item.adapter: item for item in run.dropped}
    rows: list[CandidateRecord] = []
    for adapter in EnsembleAdapter:
        if adapter in kept:
            rows.append(_kept(kept[adapter], run))
        elif adapter in discarded:
            item = discarded[adapter]
            rows.append(
                CandidateRecord(
                    adapter=adapter,
                    outcome=CandidateOutcome.DISCARDED,
                    failures=item.failures,
                    duration_ms=item.duration_ms,
                    gate_duration_ms=item.gate_duration_ms,
                )
            )
        elif adapter in dropped:
            node = dropped[adapter]
            rows.append(
                CandidateRecord(
                    adapter=adapter,
                    outcome=CandidateOutcome.DROPPED,
                    drop_reason=node.reason,
                    duration_ms=node.duration_ms,
                )
            )
    return tuple(rows)


def record_of(
    run: EnsembleRun, *, offer_id: UUID, run_key: str, config_version: str
) -> NewEnsembleRecord:
    """The run as it will be stored.

    Args:
        run: The finished run.
        offer_id: The Offer it ran on.
        run_key: The whole run's key.
        config_version: The Ensemble's configuration version.
    """
    decision = run.decision
    reason = run.reason
    return NewEnsembleRecord(
        offer_id=offer_id,
        run_key=run_key,
        config_version=config_version,
        status=run.status,
        reason=None if reason is None else reason[:MAX_RUN_REASON_LENGTH],
        winner=None if decision is None else decision.winner,
        rationale=None if decision is None else decision.rationale,
        judge_failure=run.judge_failure,
        judge_duration_ms=run.judge_duration_ms,
        judge_order=run.judge_order,
        candidates=candidate_records(run),
    )


def kept_rows(record: NewEnsembleRecord) -> tuple[CandidateRecord, ...]:
    """The record's kept rows, in adapter order."""
    return tuple(row for row in record.candidates if row.outcome is CandidateOutcome.KEPT)


def dominating(record: NewEnsembleRecord) -> tuple[EnsembleAdapter, ...]:
    """The kept candidates that beat the winner on all three of the Judge's criteria.

    Empty without a winner. A non-empty answer is a pick the scores do not support: a sign of
    position bias or of an inconsistent Judge.
    """
    winner = None if record.winner is None else record.candidate(record.winner)
    if winner is None or not winner.judged:
        return ()
    return tuple(
        row.adapter
        for row in kept_rows(record)
        if row.judged and all(getattr(row, name) > getattr(winner, name) for name in JUDGED_SCORES)
    )
