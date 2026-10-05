"""The pre-fill on Bruno's request (story 6.5): ``POST /api/offers/{ref}/form/prefill``.

The route is synchronous, like ``form/read`` (6.4 decision 2): one bounded operation with no
model call, which freezes the Offer's package (or reuses its latest version), opens a visible
browser window on its apply URL, types the frozen values and hands the window to Bruno. It is
reached only by Bruno's action on the Brief: no ``GET`` and no other route ever fills a form. It
requires ``X-ProPulse-Client: app`` or ``cli`` and a same-origin request
(:mod:`propulse.api.guard`).

- It answers ``ok: true`` with the :class:`~propulse.domain.prefill.PrefillOutcome`, whatever the
  driver's status: the operation ran, and its outcome is a domain fact (story 6.6 renders the
  statuses). The outcome names where each value went and what was declined or skipped, never a
  value.
- ``409 form_not_readable`` (``meta`` carrying the closed ``reason`` and, for a job board, its
  ``board``), ``409 form_not_read`` (the list was not read from the form: read it first) and
  ``409 form_changed`` (the frozen list is not the form's latest stored read: press again),
  ``409 already_submitted`` (the Application was marked submitted, or moved past it) and
  ``409 prefill_in_progress`` (a pre-fill of the same Application is running) and
  ``409 check_employer_site`` (the latest pre-fill ended ``page_acted`` and Bruno has not said
  he checked the employer's site, story 6.6); nothing is typed.
  A stored list that cannot be read answers ``500 store_unavailable``.
- Every refusal of Copy Package's freeze answers with its own code, unchanged
  (:func:`propulse.api.package.classify_error`): ``generation_running``, ``answers_stale``,
  ``claim_check_failed``, ``not_adapted``, ``export_failed`` and the rest.

``POST /api/offers/{ref}/form/prefill/acknowledge`` (story 6.6) records that Bruno checked
the employer's site after a ``page_acted`` pre-fill: ``ok: true`` with ``{"acknowledged":
bool}`` (``false`` when no check was pending). Same guard as the pre-fill.

The Application's status never changes here: only ``Marquer comme envoyée`` reaches
``submitted_manually`` (story 3.11).
"""

from typing import Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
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
from propulse.api.form_reading import not_readable
from propulse.api.offers import BAD_REF, parse_ref
from propulse.api.package import classify_error
from propulse.domain.prefill import PrefillOutcome
from propulse.ports.errors import (
    AlreadySubmitted,
    CheckEmployerSite,
    FormChanged,
    FormNotRead,
    FormNotReadable,
    OfferInputInvalid,
    PrefillInProgress,
)

PREFILL_PATH: Final = "/api/offers/{ref}/form/prefill"
FORM_NOT_READ: Final = "form_not_read"
FORM_CHANGED: Final = "form_changed"
ALREADY_SUBMITTED: Final = "already_submitted"
PREFILL_IN_PROGRESS: Final = "prefill_in_progress"
CHECK_EMPLOYER_SITE: Final = "check_employer_site"
ACKNOWLEDGE_PATH: Final = "/api/offers/{ref}/form/prefill/acknowledge"
PREFILL_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
PREFILL_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)


class Prefiller(Protocol):
    """Pre-fills an Offer's form; ``propulse.pipeline.prefill.Prefill`` has it."""

    def run(self, ref: UUID | int) -> PrefillOutcome:
        """Freeze the Offer's package, type it into the form, and hand the window over."""
        ...

    def acknowledge(self, ref: UUID | int) -> bool:
        """Record that Bruno checked the employer's site; whether a row was appended."""
        ...


class PrefillEnvelope(Envelope[PrefillOutcome]):
    """The envelope of ``POST /api/offers/{ref}/form/prefill``."""


class SiteChecked(BaseModel):
    """What the acknowledgement answers.

    Attributes:
        acknowledged: Whether a pending check was recorded (``false``: none was pending).
    """

    acknowledged: bool


class SiteCheckedEnvelope(Envelope[SiteChecked]):
    """The envelope of ``POST /api/offers/{ref}/form/prefill/acknowledge``."""


def _prefill(service: Prefiller, ref: UUID | int) -> JSONResponse:
    try:
        outcome = service.run(ref)
    except FormNotReadable as err:
        return not_readable(err)
    except FormNotRead as err:
        return failure(FORM_NOT_READ, str(err), HTTP_CONFLICT)
    except FormChanged as err:
        return failure(FORM_CHANGED, str(err), HTTP_CONFLICT)
    except AlreadySubmitted as err:
        return failure(ALREADY_SUBMITTED, str(err), HTTP_CONFLICT)
    except PrefillInProgress as err:
        return failure(PREFILL_IN_PROGRESS, str(err), HTTP_CONFLICT)
    except CheckEmployerSite as err:
        return failure(CHECK_EMPLOYER_SITE, str(err), HTTP_CONFLICT)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(outcome.model_dump(mode="json"))


def _acknowledge(service: Prefiller, ref: UUID | int) -> JSONResponse:
    try:
        acknowledged = service.acknowledge(ref)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(SiteChecked(acknowledged=acknowledged).model_dump(mode="json"))


def build_prefill_router(service: Prefiller) -> APIRouter:
    """The pre-fill route around ``service``; the blocking operation runs in the thread pool."""
    router = APIRouter()

    @router.post(PREFILL_PATH, response_model=PrefillEnvelope, responses=PREFILL_ERRORS)
    async def prefill_form(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, PREFILL_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return await run_in_threadpool(_prefill, service, parsed)

    @router.post(ACKNOWLEDGE_PATH, response_model=SiteCheckedEnvelope, responses=PREFILL_ERRORS)
    async def acknowledge_site_check(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, PREFILL_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return await run_in_threadpool(_acknowledge, service, parsed)

    return router
