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

``POST /api/offers/{ref}/ensemble/override`` (story 4.5) records Bruno's choice of a kept
candidate over the Judge's pick: the body is exactly ``{"run_id": <uuid>, "adapter": <adapter>}``
(at most 1 000 bytes), the route requires ``X-ProPulse-Client: app`` or ``cli`` and no
cross-site request, and it calls no model. It answers the run's view with ``chosen`` set to the
override recorded. A run that is no longer the Offer's latest is refused with
``override_stale`` (409, read the run again), one whose inputs changed with
``override_inputs_changed`` (409, re-run the Ensemble), an Application already marked
submitted with ``application_submitted`` (409), and an adapter the run did not keep with
``not_selectable`` (422); nothing is stored then. Every run view carries ``judge_winner`` (the
Judge's pick, unchanged by an override) and ``chosen`` (the latest override's adapter while the
adaptation it adopted is the current one, else ``null``).

Story 4.6: ``POST /api/offers/{ref}/ensemble`` accepts ``X-ProPulse-Client: app`` too, and
an optional body of exactly ``{"force": <bool>}`` (at most 1 000 bytes; no body means
``false``). With ``force``, the Ensemble alone is re-run on the same inputs, a fresh run stored
append-only: the hydration, the field list and the baseline adaptation are never recomputed.
Before running, the run's projected cost is checked against the live cap: a breach answers
``cost_cap_exceeded`` (503) and runs nothing; a plan reaching a hosted model that cannot be
projected answers ``estimate_unavailable`` (503) and runs nothing. A ``Content-Length`` over the
body cap is refused before the body is read. With generation's Ensemble on, the new winner is
adopted as the Offer's adapted CV. ``GET /api/offers/{ref}/ensemble/estimate`` answers that
projection (:class:`EnsembleEstimateView`): one run's projected cost in micro-euros (three
adapter calls, three extractor calls, one Judge call; 0 on local models), the month's spend
and the cap, and whether every chain is local. It calls no model; ``estimate_unavailable``
(500) when no projection or pricing is there.

The work is done by an :class:`EnsembleRunner` and an :class:`EnsembleOverrider` the
composition root injects, so this ring never imports the Ensemble (AD-12).
"""

from typing import Any, Final, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    COST_CAP_EXCEEDED,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    HTTP_UNAVAILABLE,
    INVALID_INPUT,
    error_responses,
    failure,
    ok,
    report_failure,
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
from propulse.domain.ensemble_estimate import EnsembleEstimate
from propulse.domain.ensemble_override import EnsembleOverride
from propulse.domain.ensemble_record import CandidateOutcome, CandidateRecord, EnsembleRecord
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.ports.errors import (
    ApplicationSubmitted,
    CostCapExceeded,
    EnsembleBusy,
    EstimateUnavailable,
    NotSelectable,
    OfferInputInvalid,
    OverrideInputsChanged,
    OverrideStale,
    StoreError,
)

ENSEMBLE_PATH: Final = "/api/offers/{ref}/ensemble"
LATEST_PATH: Final = "/api/offers/{ref}/ensemble/latest"
ESTIMATE_PATH: Final = "/api/offers/{ref}/ensemble/estimate"
RUN_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
MAX_RUN_BODY_BYTES: Final = 1_000
RUN_BODY_MESSAGE: Final = 'the body must be empty or exactly {"force": true | false}'
ESTIMATE_UNAVAILABLE: Final = "estimate_unavailable"
ESTIMATE_UNAVAILABLE_MESSAGE: Final = (
    "the Ensemble's cost could not be estimated: check the app's output"
)
OVERRIDE_PATH: Final = "/api/offers/{ref}/ensemble/override"
OVERRIDE_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
OVERRIDE_STALE: Final = "override_stale"
NOT_SELECTABLE: Final = "not_selectable"
OVERRIDE_INPUTS_CHANGED: Final = "override_inputs_changed"
APPLICATION_SUBMITTED: Final = "application_submitted"
MAX_OVERRIDE_BODY_BYTES: Final = 1_000
OVERRIDE_BODY_MESSAGE: Final = (
    'the body must be exactly {"run_id": "<uuid>", "adapter": "ats" | "recruiter" | "balanced"}'
)
ENSEMBLE_ACTION: Final = "ensemble"
ENSEMBLE_BUSY: Final = "ensemble_busy"
ENSEMBLE_NOT_RUN: Final = "ensemble_not_run"
ROW_INVALID: Final = "a stored Ensemble run could not be read back"
RUN_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR, HTTP_UNAVAILABLE
)
ESTIMATE_ERRORS: Final = error_responses(HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR)
LATEST_ERRORS: Final = error_responses(HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
OVERRIDE_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)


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
        judge_winner: The Judge's pick, as stored: never changed by an override (story 4.5).
        chosen: The adapter Bruno chose, by the run's latest override; ``None`` without one.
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
    judge_winner: EnsembleAdapter | None = None
    chosen: EnsembleAdapter | None = None


class EnsembleEstimateView(BaseModel):
    """What ``GET /api/offers/{ref}/ensemble/estimate`` answers: one run's projected cost.

    Attributes:
        display_no: The Offer's number.
        projected_micro_eur: One run's projection (three adapter calls, three extractor calls,
            one Judge call), each at the dearest hosted row of its role's fallback chain,
            every attempt counted; 0 when every chain runs locally.
        spent_micro_eur: What the month has spent so far.
        cap_micro_eur: The monthly cap.
        remaining_micro_eur: What is left of the cap this month; never negative.
        breaches_cap: Whether a hosted projection would take the month over its cap; never
            for a projection of 0.
        local: Whether every call's whole fallback chain runs on local models.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_no: int
    projected_micro_eur: int = Field(ge=0)
    spent_micro_eur: int = Field(ge=0)
    cap_micro_eur: int = Field(ge=0)
    remaining_micro_eur: int = Field(ge=0)
    breaches_cap: bool
    local: bool


class EnsembleEstimateViewEnvelope(Envelope[EnsembleEstimateView]):
    """The envelope of ``GET /api/offers/{ref}/ensemble/estimate``."""


class RunBody(BaseModel):
    """The optional body of ``POST /api/offers/{ref}/ensemble``.

    Attributes:
        force: Re-run the Ensemble alone, after the pre-run cap check (story 4.6).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    force: bool = False


RUN_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": False,
        "content": {"application/json": {"schema": RunBody.model_json_schema()}},
    }
}


class OverrideBody(BaseModel):
    """The body of ``POST /api/offers/{ref}/ensemble/override``: the run shown, the choice.

    Attributes:
        run_id: The run Bruno was shown.
        adapter: The kept candidate he chose.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    adapter: EnsembleAdapter


def _override_schema() -> dict[str, Any]:
    """The body's schema, its adapter referring to the ``EnsembleAdapter`` component."""
    schema = OverrideBody.model_json_schema(ref_template="#/components/schemas/{model}")
    schema.pop("$defs", None)  # the run view already declares ``EnsembleAdapter``
    return schema


OVERRIDE_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": _override_schema()}},
    }
}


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

    def rerun(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        """Re-run the Ensemble alone on the Offer ``ref``, after the pre-run cap check."""
        ...

    def estimate(self, ref: UUID | int) -> tuple[Offer, EnsembleEstimate]:
        """The Offer ``ref`` and one run's projected cost against the month; no model call."""
        ...


class EnsembleOverrider(Protocol):
    """What the override route needs (story 4.5); ``EnsembleOverrides`` has it."""

    def live(self, offer: Offer, record: EnsembleRecord) -> EnsembleAdapter | None:
        """The adapter Bruno chose in the run ``run_id``, or ``None``."""
        ...

    def choose(
        self, ref: UUID | int, run_id: UUID, adapter: EnsembleAdapter
    ) -> tuple[Offer, EnsembleRecord, EnsembleOverride]:
        """Record his choice of ``adapter`` in the run ``run_id`` of the Offer ``ref``."""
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


def record_view(
    offer: Offer, record: EnsembleRecord, chosen: EnsembleAdapter | None = None
) -> EnsembleRunView:
    """The stored run as answered: as written, adapters, scores, verdicts, gates and reasons.

    Args:
        offer: The Offer.
        record: Its stored run.
        chosen: Bruno's live choice in the run (story 4.5), or ``None``.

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
        judge_winner=record.winner,
        chosen=chosen,
    )


def _chosen(
    overrider: EnsembleOverrider | None, offer: Offer, record: EnsembleRecord
) -> EnsembleAdapter | None:
    return None if overrider is None else overrider.live(offer, record)


def _run(
    service: EnsembleRunner,
    overrider: EnsembleOverrider | None,
    ref: UUID | int,
    *,
    force: bool = False,
) -> JSONResponse:
    try:
        offer, record = service.rerun(ref) if force else service.run(ref)
        view = record_view(offer, record, _chosen(overrider, offer, record))
    except EnsembleBusy as err:  # its message names the Offer and the remedy only
        return failure(ENSEMBLE_BUSY, str(err), HTTP_CONFLICT)
    except CostCapExceeded as err:  # its message names the amounts and the remedy only
        return failure(COST_CAP_EXCEEDED, str(err), HTTP_UNAVAILABLE)
    except EstimateUnavailable as err:  # its message is ours: what is missing, never a secret
        return failure(ESTIMATE_UNAVAILABLE, str(err), HTTP_UNAVAILABLE)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(view.model_dump(mode="json"))


def _latest(
    service: EnsembleRunner, overrider: EnsembleOverrider | None, ref: UUID | int
) -> JSONResponse:
    try:
        offer, record = service.latest(ref)
        chosen = None if record is None else _chosen(overrider, offer, record)
        view = None if record is None else record_view(offer, record, chosen)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    if view is None:
        message = (
            f"the Ensemble has not run on Offer #{offer.display_no} yet: run "
            f"`uv run python -m companion offer ensemble {offer.display_no}`"
        )
        return failure(ENSEMBLE_NOT_RUN, message, HTTP_NOT_FOUND)
    return ok(view.model_dump(mode="json"))


def estimate_view(offer: Offer, estimate: EnsembleEstimate) -> EnsembleEstimateView:
    """The estimate as answered."""
    return EnsembleEstimateView(
        display_no=offer.display_no,
        projected_micro_eur=estimate.projected_micro_eur,
        spent_micro_eur=estimate.spent_micro_eur,
        cap_micro_eur=estimate.cap_micro_eur,
        remaining_micro_eur=estimate.remaining_micro_eur,
        breaches_cap=estimate.breaches_cap,
        local=estimate.local,
    )


def _estimate(service: EnsembleRunner, ref: UUID | int) -> JSONResponse:
    try:
        offer, estimate = service.estimate(ref)
    except EstimateUnavailable as err:  # no projection or pricing: recorded by type
        report_failure(ESTIMATE_UNAVAILABLE, err)
        return failure(ESTIMATE_UNAVAILABLE, ESTIMATE_UNAVAILABLE_MESSAGE, HTTP_ERROR)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(estimate_view(offer, estimate).model_dump(mode="json"))


def declared_too_long(request: Request) -> bool:
    """Whether the request's ``Content-Length`` is over the cap, or not a length at all."""
    declared = request.headers.get("content-length")
    if declared is None:
        return False
    return not declared.isdigit() or int(declared) > MAX_RUN_BODY_BYTES


def parse_run(raw: bytes) -> RunBody | None:
    """The run's options in ``raw`` (an empty body means none), or ``None`` when invalid."""
    if len(raw) > MAX_RUN_BODY_BYTES:
        return None
    if not raw.strip():
        return RunBody()
    try:
        return RunBody.model_validate_json(raw, strict=True)
    except ValidationError:  # the body is never echoed back
        return None


def _override(overrider: EnsembleOverrider, ref: UUID | int, body: OverrideBody) -> JSONResponse:
    try:
        offer, record, stored = overrider.choose(ref, body.run_id, body.adapter)
        view = record_view(offer, record, stored.to_adapter)
    except OverrideStale as err:  # its message names the Offer and the remedy only
        return failure(OVERRIDE_STALE, str(err), HTTP_CONFLICT)
    except OverrideInputsChanged as err:  # likewise
        return failure(OVERRIDE_INPUTS_CHANGED, str(err), HTTP_CONFLICT)
    except ApplicationSubmitted as err:  # likewise
        return failure(APPLICATION_SUBMITTED, str(err), HTTP_CONFLICT)
    except NotSelectable as err:  # its message names the adapter only
        return failure(NOT_SELECTABLE, str(err), HTTP_INVALID)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(view.model_dump(mode="json"))


def parse_override(raw: bytes) -> OverrideBody | None:
    """The choice in ``raw``, or ``None`` when it is not exactly ``{run_id, adapter}``."""
    if len(raw) > MAX_OVERRIDE_BODY_BYTES:
        return None
    try:
        return OverrideBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def build_ensemble_router(
    service: EnsembleRunner, overrider: EnsembleOverrider | None = None
) -> APIRouter:
    """Build the Ensemble's routes around ``service``, the override route around ``overrider``.

    Returns:
        The router; without ``overrider``, no override route and every ``chosen`` is ``null``.
        The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    @router.post(
        ENSEMBLE_PATH,
        response_model=EnsembleRunViewEnvelope,
        responses=RUN_ERRORS,
        openapi_extra=RUN_BODY,
    )
    async def ensemble(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, RUN_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        if declared_too_long(request):  # refused before a byte of it is read
            return failure(INVALID_INPUT, RUN_BODY_MESSAGE, HTTP_INVALID)
        body = parse_run(await request.body())
        if body is None:
            return failure(INVALID_INPUT, RUN_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(_run, service, overrider, parsed, force=body.force)

    @router.get(
        ESTIMATE_PATH, response_model=EnsembleEstimateViewEnvelope, responses=ESTIMATE_ERRORS
    )
    def estimate(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return _estimate(service, parsed)

    @router.get(LATEST_PATH, response_model=EnsembleRunViewEnvelope, responses=LATEST_ERRORS)
    def latest(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return _latest(service, overrider, parsed)

    if overrider is not None:
        chooser = overrider

        @router.post(
            OVERRIDE_PATH,
            response_model=EnsembleRunViewEnvelope,
            responses=OVERRIDE_ERRORS,
            openapi_extra=OVERRIDE_BODY,
        )
        async def override(request: Request, ref: str) -> JSONResponse:
            refusal = guard.refused(request, OVERRIDE_CLIENTS)
            if refusal is not None:
                return refusal
            parsed = parse_ref(ref)
            if parsed is None:
                return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
            body = parse_override(await request.body())
            if body is None:
                return failure(INVALID_INPUT, OVERRIDE_BODY_MESSAGE, HTTP_INVALID)
            return await run_in_threadpool(_override, chooser, parsed, body)

    return router
