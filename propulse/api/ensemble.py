"""The Ensemble's demo endpoint (stories 4.1 and 4.2), behind the first-run gate.

``POST /api/offers/{ref}/ensemble`` runs the three adapter→gate chains at once on one Offer,
synchronously, and answers what each did: ``data`` is :class:`EnsembleRunView`, the run's
status (``ok``, ``degraded`` or ``no_survivor``) and reason, each survivor's adapter, role,
durations, section headings and missing keywords, each discarded candidate's gates and rule
codes, and each dropped node's reason. It never answers CV text, and nothing is stored. It
requires ``X-ProPulse-Client: cli``, like every state-changing route, and is a model route, so
it waits for a green gate.

Errors are those of ``POST /api/offers/{ref}/adapt`` (:func:`propulse.api.package.classify_error`):
``offer_not_hydrated``, ``offer_not_scored`` and ``no_cv_imported`` (409), ``offer_not_found``
(404), ``invalid_input`` (422), ``store_unavailable`` (500); and ``ensemble_busy`` (409) while
a run of the same Offer is in progress, which is refused rather than queued. A run without a
survivor is still answered ``ok``: each discard and drop names its reason, and the client says
what to do.

The work is done by an :class:`EnsembleRunner` the composition root injects, so this ring
never imports the Ensemble (AD-12).
"""

from typing import Final, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from propulse.api import guard
from propulse.api.common import CLIENT_VALUE, HTTP_CONFLICT, failure, ok
from propulse.api.offers import BAD_REF, parse_ref
from propulse.api.package import classify_error
from propulse.domain.ensemble import (
    EnsembleAdapter,
    EnsembleRun,
    GateFailure,
    RunStatus,
    section_headings,
)
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.ports.errors import EnsembleBusy, OfferInputInvalid

ENSEMBLE_PATH: Final = "/api/offers/{ref}/ensemble"
ENSEMBLE_ACTION: Final = "ensemble"
ENSEMBLE_BUSY: Final = "ensemble_busy"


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
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    status: Literal["kept"] = "kept"
    duration_ms: int = Field(ge=0)
    gate_duration_ms: int = Field(default=0, ge=0)
    sections: tuple[str, ...]
    missing_keywords: tuple[str, ...] = ()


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
    """What ``POST /api/offers/{ref}/ensemble`` answers.

    Attributes:
        display_no: The Offer's number.
        status: ``ok`` with two survivors or more, ``degraded`` with one, ``no_survivor``
            with none.
        reason: Why the run is degraded or has no survivor; ``None`` when ``ok``.
        survivors: The survivors, in adapter order.
        discarded: The candidates a gate discarded, in adapter order.
        dropped: The dropped nodes, in adapter order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_no: int
    status: RunStatus
    reason: str | None = None
    survivors: tuple[CandidateView, ...]
    discarded: tuple[DiscardedView, ...] = ()
    dropped: tuple[DroppedView, ...]


class EnsembleRunner(Protocol):
    """What the endpoint needs; ``propulse.ensemble.service.EnsembleService`` has it."""

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRun]:
        """Run the Ensemble on the Offer ``ref``."""
        ...


def run_view(offer: Offer, run: EnsembleRun) -> EnsembleRunView:
    """The run as answered: adapters, statuses, durations, headings, gates and reasons only."""
    return EnsembleRunView(
        display_no=offer.display_no,
        status=run.status,
        reason=run.reason,
        survivors=tuple(
            CandidateView(
                adapter=survivor.adapter,
                role=survivor.role,
                duration_ms=survivor.duration_ms,
                gate_duration_ms=survivor.gate_duration_ms,
                sections=section_headings(survivor.cv),
                missing_keywords=survivor.missing_keywords,
            )
            for survivor in run.survivors
        ),
        discarded=tuple(
            DiscardedView(
                adapter=item.adapter,
                role=item.role,
                duration_ms=item.duration_ms,
                gate_duration_ms=item.gate_duration_ms,
                failures=item.failures,
            )
            for item in run.discarded
        ),
        dropped=tuple(
            DroppedView(
                adapter=item.adapter,
                role=item.role,
                duration_ms=item.duration_ms,
                reason=item.reason,
            )
            for item in run.dropped
        ),
    )


def _run(service: EnsembleRunner, ref: UUID | int) -> JSONResponse:
    try:
        offer, run = service.run(ref)
    except EnsembleBusy as err:  # its message names the Offer and the remedy only
        return failure(ENSEMBLE_BUSY, str(err), HTTP_CONFLICT)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(run_view(offer, run).model_dump(mode="json"))


def build_ensemble_router(service: EnsembleRunner) -> APIRouter:
    """Build the Ensemble's route around ``service``.

    Returns:
        The router. The blocking service call runs in the thread pool.
    """
    router = APIRouter()

    @router.post(ENSEMBLE_PATH)
    def ensemble(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, (CLIENT_VALUE,))
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return _run(service, parsed)

    return router
