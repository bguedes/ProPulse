"""Bruno records that he submitted an Application (story 3.11): one named action, no status field.

``POST /api/offers/{ref}/application/mark-submitted`` takes no body: the route is the action.
It applies ``mark_submitted`` through the injected :class:`SubmissionService`
(``pipeline.submission.Submission``) and answers :class:`MarkedSubmitted`: ``{"status",
"from_status", "package_version", "at"}``. It requires ``X-ProPulse-Client: app`` (the Brief's
``Mark as submitted``) or ``cli``, and refuses a ``Sec-Fetch-Site`` other than ``same-origin``,
so another site cannot mark an Application.

Errors use the envelope: ``not_frozen`` (409: no package is frozen yet, so there is nothing to
have submitted), ``illegal_transition`` (409: the Application's status does not allow the
action; the message names the current status), ``offer_not_hydrated`` (409: the Offer has no
Application, as Copy Package refuses it), then those of :mod:`propulse.api.offers`
(``invalid_input``, ``offer_not_found``, ``store_unavailable``, ``offer_failed``). A 500 is
recorded as ``api.request_failed`` (its error type only).
"""

from typing import Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from propulse.api import guard, offers
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    Classified,
    ErrorTable,
    classify,
    error_responses,
    failure,
    ok,
    report_failure,
)
from propulse.api.envelope import Envelope
from propulse.api.offers import BAD_REF, parse_ref
from propulse.domain.applications import (
    ApplicationStatus,
    ApplicationTransition,
    IllegalTransition,
)
from propulse.ports.errors import NotFrozen, OfferInputInvalid, OfferNotHydrated

MARK_SUBMITTED_PATH: Final = "/api/offers/{ref}/application/mark-submitted"
NOT_FROZEN: Final = "not_frozen"
ILLEGAL_TRANSITION: Final = "illegal_transition"
MARK_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
"""The Brief's ``Mark as submitted`` and the command line."""
CROSS_SITE_MESSAGE: Final = "an Application is marked submitted only from ProPulse's own page"

ERRORS: Final[ErrorTable] = (
    (NotFrozen, NOT_FROZEN, HTTP_CONFLICT),
    (IllegalTransition, ILLEGAL_TRANSITION, HTTP_CONFLICT),
    (OfferNotHydrated, "offer_not_hydrated", HTTP_CONFLICT),
)

MARK_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)


class MarkedSubmitted(BaseModel):
    """What ``mark-submitted`` answers: the new status and what was submitted.

    Attributes:
        status: The Application's status now: ``submitted_manually``.
        from_status: Its status before.
        package_version: The frozen package version recorded as submitted.
        at: When it was marked; UTC ISO-8601 with a trailing ``Z``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: ApplicationStatus
    from_status: ApplicationStatus
    package_version: int = Field(ge=1)
    at: str

    @classmethod
    def of(cls, marked: ApplicationTransition) -> "MarkedSubmitted":
        """The answer of the transition ``marked``.

        Raises:
            ValueError: The transition names no package version.
        """
        if marked.package_version is None:
            raise ValueError("a mark_submitted transition names its package version")
        return cls(
            status=marked.to_status,
            from_status=marked.from_status,
            package_version=marked.package_version,
            at=marked.at,
        )


class MarkedSubmittedEnvelope(Envelope[MarkedSubmitted]):
    """The envelope of ``POST /api/offers/{ref}/application/mark-submitted``."""


class SubmissionService(Protocol):
    """What the route needs; ``propulse.pipeline.submission.Submission`` has it."""

    def mark_submitted(self, ref: UUID | int) -> ApplicationTransition:
        """Record that Bruno submitted the Offer ``ref``'s Application."""
        ...


def classify_error(err: Exception) -> Classified:
    """The code, message and HTTP status of ``err``; a 500 is recorded by its type only."""
    code, message, status = classify(err, ERRORS + offers.ERRORS, offers.FALLBACK)
    if status >= HTTP_ERROR:
        report_failure(code, err)
    return code, message, status


def _error(err: Exception) -> JSONResponse:
    return failure(*classify_error(err))


def _mark(service: SubmissionService, ref: UUID | int) -> JSONResponse:
    try:
        marked = MarkedSubmitted.of(service.mark_submitted(ref))
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    return ok(marked.model_dump(mode="json"))


def build_applications_router(service: SubmissionService) -> APIRouter:
    """Build the mark route around ``service``; the blocking call runs in the thread pool."""
    router = APIRouter()

    @router.post(MARK_SUBMITTED_PATH, response_model=MarkedSubmittedEnvelope, responses=MARK_ERRORS)
    def mark_submitted(request: Request, ref: str) -> JSONResponse:
        refused = guard.refused(request, MARK_CLIENTS, site_message=CROSS_SITE_MESSAGE)
        if refused is not None:
            return refused
        parsed = parse_ref(ref)
        if parsed is None:
            return _error(OfferInputInvalid("ref", BAD_REF))
        return _mark(service, parsed)

    return router
