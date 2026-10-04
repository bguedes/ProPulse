"""The Ensemble's endpoints (stories 4.1 to 4.3), the run behind the first-run gate.

``POST /api/offers/{ref}/ensemble`` runs the three adapter→gate chains at once on one Offer,
then the Judge, synchronously; the run is stored, and what is answered is the stored run:
``data`` is :class:`EnsembleRunView`, the run's status (``ok``, ``degraded``, ``no_survivor``
or ``judge_unavailable``) and reason, the Judge's winner and one-line rationale, each
survivor's adapter, role, durations, section headings, missing keywords, its four scores (the
Judge's keyword recall, narrative coherence and tone alignment, and the computed
section-header regularity), its factual preservation (always ``enforced``: the claim gate
enforced it) and the Judge's one-line verdict, each discarded candidate's gates and rule codes,
and each dropped node's reason. It never answers CV text. It requires ``X-ProPulse-Client:
cli``, like every state-changing route, and is a model route, so it waits for a green gate.

``GET /api/offers/{ref}/ensemble/latest`` answers the Offer's latest stored run in the same
shape, read back as written and never recomputed (story 4.4 displays it); ``ensemble_not_run``
(404) before its first run.

Errors are those of ``POST /api/offers/{ref}/adapt`` (:func:`propulse.api.package.classify_error`):
``offer_not_hydrated``, ``offer_not_scored`` and ``no_cv_imported`` (409), ``offer_not_found``
(404), ``invalid_input`` (422), ``store_unavailable`` (500); and ``ensemble_busy`` (409) while
a run of the same Offer is in progress, which is refused rather than queued. A run without a
survivor, or whose Judge gave no decision, is still answered ``ok``: each discard, drop and the
Judge's failure names its reason, and the client says what to do.

The work is done by an :class:`EnsembleRunner` the composition root injects, so this ring
never imports the Ensemble (AD-12).
"""

from typing import Final, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from propulse.api import guard
from propulse.api.common import (
    CLIENT_VALUE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope
from propulse.api.offers import BAD_REF, parse_ref
from propulse.api.package import classify_error
from propulse.domain.ensemble import (
    EnsembleAdapter,
    FactualPreservation,
    GateFailure,
    RunStatus,
    section_headings,
)
from propulse.domain.ensemble_record import CandidateOutcome, CandidateRecord, EnsembleRecord
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.ports.errors import EnsembleBusy, OfferInputInvalid, StoreError

ENSEMBLE_PATH: Final = "/api/offers/{ref}/ensemble"
LATEST_PATH: Final = "/api/offers/{ref}/ensemble/latest"
ENSEMBLE_ACTION: Final = "ensemble"
ENSEMBLE_BUSY: Final = "ensemble_busy"
ENSEMBLE_NOT_RUN: Final = "ensemble_not_run"
ROW_INVALID: Final = "a stored Ensemble run could not be read back"
RUN_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)
LATEST_ERRORS: Final = error_responses(HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)


class CandidateView(BaseModel):
    """One survivor, as the command prints it: never a word of the CV.

    Attributes:
        adapter: The adapter.
        role: Its role.
        status: ``kept``: it passed every blocking gate.
        duration_ms: How long its adapter node ran.
        gate_duration_ms: How long its gate node ran.
        sections: The candidate's non-empty sections, each with its item count.
        missing_keywords: The Offer's keywords absent from its opening sections: flagged only.
        keyword_recall: The Judge's score, 0 to 100; ``None`` when the Judge gave no decision.
        narrative_coherence: Likewise.
        tone_alignment: Likewise.
        section_header_regularity: The computed score, 0 to 100.
        factual_preservation: ``enforced``: the claim gate enforced it; never scored.
        verdict: The Judge's one-line verdict; ``None`` when the Judge gave no decision.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    status: Literal["kept"] = "kept"
    duration_ms: int = Field(ge=0)
    gate_duration_ms: int = Field(default=0, ge=0)
    sections: tuple[str, ...]
    missing_keywords: tuple[str, ...] = ()
    keyword_recall: int | None = None
    narrative_coherence: int | None = None
    tone_alignment: int | None = None
    section_header_regularity: int
    factual_preservation: FactualPreservation = "enforced"
    verdict: str | None = None


class DiscardedView(BaseModel):
    """One candidate a gate discarded.

    Attributes:
        adapter: The adapter.
        role: Its role.
        status: ``discarded``.
        duration_ms: How long its adapter node ran.
        gate_duration_ms: How long its gate node ran.
        failures: Each gate that discarded it, with its rule codes; never a word of the CV.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    status: Literal["discarded"] = "discarded"
    duration_ms: int = Field(ge=0)
    gate_duration_ms: int = Field(default=0, ge=0)
    failures: tuple[GateFailure, ...] = Field(min_length=1)


class DroppedView(BaseModel):
    """One dropped node.

    Attributes:
        adapter: The adapter.
        role: Its role.
        status: ``dropped``.
        duration_ms: How long its node ran before it was dropped.
        reason: ``timeout``, or the type of the error its node raised.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    status: Literal["dropped"] = "dropped"
    duration_ms: int = Field(ge=0)
    reason: str


class EnsembleRunView(BaseModel):
    """What ``POST /api/offers/{ref}/ensemble`` and ``GET …/ensemble/latest`` answer.

    Attributes:
        display_no: The Offer's number.
        run_id: The stored run's id.
        created_at: When it was stored, UTC, ISO 8601.
        status: ``ok`` with two survivors or more, ``degraded`` with one, ``no_survivor``
            with none, ``judge_unavailable`` when the Judge gave no decision.
        reason: Why the run is not ``ok``; ``None`` when it is.
        winner: The Judge's pick, a survivor; ``None`` without one.
        rationale: The Judge's one-line rationale; ``None`` without a winner.
        judge_failure: Why the Judge gave no decision (``timeout``, an error's type or an
            invalid pick); set exactly when the status is ``judge_unavailable``.
        judge_order: The order the survivors were shown to the Judge.
        survivors: The survivors, in adapter order.
        discarded: The candidates a gate discarded, in adapter order.
        dropped: The dropped nodes, in adapter order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_no: int
    run_id: UUID
    created_at: str
    status: RunStatus
    reason: str | None = None
    winner: EnsembleAdapter | None = None
    rationale: str | None = None
    judge_failure: str | None = None
    judge_order: tuple[EnsembleAdapter, ...] = ()
    survivors: tuple[CandidateView, ...]
    discarded: tuple[DiscardedView, ...] = ()
    dropped: tuple[DroppedView, ...]


class EnsembleRunViewEnvelope(Envelope[EnsembleRunView]):
    """The envelope of ``POST /api/offers/{ref}/ensemble`` and ``GET …/ensemble/latest``."""


class EnsembleRunner(Protocol):
    """What the endpoints need; ``propulse.ensemble.service.EnsembleService`` has it."""

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        """Run the Ensemble on the Offer ``ref``; answer the stored run."""
        ...

    def latest(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord | None]:
        """The Offer ``ref`` and its latest stored run, or ``None``."""
        ...


def _kept(row: CandidateRecord) -> CandidateView:
    if row.cv is None or row.section_header_regularity is None:  # a kept row always has both
        raise StoreError(ROW_INVALID)
    return CandidateView(
        adapter=row.adapter,
        role=row.adapter.role,
        duration_ms=row.duration_ms,
        gate_duration_ms=row.gate_duration_ms,
        sections=section_headings(row.cv),
        missing_keywords=row.missing_keywords,
        keyword_recall=row.keyword_recall,
        narrative_coherence=row.narrative_coherence,
        tone_alignment=row.tone_alignment,
        section_header_regularity=row.section_header_regularity,
        verdict=row.verdict,
    )


def _dropped(row: CandidateRecord) -> DroppedView:
    if not row.drop_reason:  # a dropped row always names its reason
        raise StoreError(ROW_INVALID)
    return DroppedView(
        adapter=row.adapter,
        role=row.adapter.role,
        duration_ms=row.duration_ms,
        reason=row.drop_reason,
    )


def record_view(offer: Offer, record: EnsembleRecord) -> EnsembleRunView:
    """The stored run as answered: as written, adapters, scores, verdicts, gates and reasons.

    Raises:
        StoreError: A row does not hold what a stored run holds.
    """
    rows = record.candidates
    return EnsembleRunView(
        display_no=offer.display_no,
        run_id=record.id,
        created_at=record.created_at,
        status=record.status,
        reason=record.reason,
        winner=record.winner,
        rationale=record.rationale,
        judge_failure=record.judge_failure,
        judge_order=record.judge_order,
        survivors=tuple(_kept(row) for row in rows if row.outcome is CandidateOutcome.KEPT),
        discarded=tuple(
            DiscardedView(
                adapter=row.adapter,
                role=row.adapter.role,
                duration_ms=row.duration_ms,
                gate_duration_ms=row.gate_duration_ms,
                failures=row.failures,
            )
            for row in rows
            if row.outcome is CandidateOutcome.DISCARDED
        ),
        dropped=tuple(_dropped(row) for row in rows if row.outcome is CandidateOutcome.DROPPED),
    )


def _run(service: EnsembleRunner, ref: UUID | int) -> JSONResponse:
    try:
        offer, record = service.run(ref)
        view = record_view(offer, record)
    except EnsembleBusy as err:  # its message names the Offer and the remedy only
        return failure(ENSEMBLE_BUSY, str(err), HTTP_CONFLICT)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(view.model_dump(mode="json"))


def _latest(service: EnsembleRunner, ref: UUID | int) -> JSONResponse:
    try:
        offer, record = service.latest(ref)
        view = None if record is None else record_view(offer, record)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    if view is None:
        message = (
            f"the Ensemble has not run on Offer #{offer.display_no} yet: run "
            f"`uv run python -m companion offer ensemble {offer.display_no}`"
        )
        return failure(ENSEMBLE_NOT_RUN, message, HTTP_NOT_FOUND)
    return ok(view.model_dump(mode="json"))


def build_ensemble_router(service: EnsembleRunner) -> APIRouter:
    """Build the Ensemble's routes around ``service``.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    @router.post(ENSEMBLE_PATH, response_model=EnsembleRunViewEnvelope, responses=RUN_ERRORS)
    def ensemble(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, (CLIENT_VALUE,))
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return _run(service, parsed)

    @router.get(LATEST_PATH, response_model=EnsembleRunViewEnvelope, responses=LATEST_ERRORS)
    def latest(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return _latest(service, parsed)

    return router
