"""The Ensemble's demo endpoint (story 4.1), behind the first-run gate.

``POST /api/offers/{ref}/ensemble`` runs the three adapters at once on one Offer, synchronously,
and answers what each did: ``data`` is :class:`EnsembleRunView`, each candidate's adapter, role,
status, duration and section headings, and each dropped node's reason. It never answers CV
text, and nothing is stored. It requires ``X-ProPulse-Client: cli``, like every state-changing
route, and is a model route, so it waits for a green gate.

Errors are those of ``POST /api/offers/{ref}/adapt`` (:func:`propulse.api.package.classify_error`):
``offer_not_hydrated``, ``offer_not_scored`` and ``no_cv_imported`` (409), ``offer_not_found``
(404), ``invalid_input`` (422), ``store_unavailable`` (500); and ``ensemble_busy`` (409) while
a run of the same Offer is in progress, which is refused rather than queued. A run whose every
node was dropped is still answered ``ok``: each drop names its reason, and the client says what
to do.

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
from propulse.domain.ensemble import EnsembleAdapter, EnsembleRun, section_headings
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.ports.errors import EnsembleBusy, OfferInputInvalid

ENSEMBLE_PATH: Final = "/api/offers/{ref}/ensemble"
ENSEMBLE_ACTION: Final = "ensemble"
ENSEMBLE_BUSY: Final = "ensemble_busy"


class CandidateView(BaseModel):
    """One candidate, as the command prints it: never a word of the CV.

    Attributes:
        adapter: The adapter.
        role: Its role.
        status: ``ok``.
        duration_ms: How long its node ran.
        sections: The candidate's non-empty sections, each with its item count.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    status: Literal["ok"] = "ok"
    duration_ms: int = Field(ge=0)
    sections: tuple[str, ...]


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
        candidates: The candidates, in adapter order.
        dropped: The dropped nodes, in adapter order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_no: int
    candidates: tuple[CandidateView, ...]
    dropped: tuple[DroppedView, ...]


class EnsembleRunner(Protocol):
    """What the endpoint needs; ``propulse.ensemble.service.EnsembleService`` has it."""

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRun]:
        """Run the Ensemble on the Offer ``ref``."""
        ...


def run_view(offer: Offer, run: EnsembleRun) -> EnsembleRunView:
    """The run as answered: adapters, statuses, durations, headings and reasons only."""
    return EnsembleRunView(
        display_no=offer.display_no,
        candidates=tuple(
            CandidateView(
                adapter=candidate.adapter,
                role=candidate.role,
                duration_ms=candidate.duration_ms,
                sections=section_headings(candidate.cv),
            )
            for candidate in run.candidates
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
