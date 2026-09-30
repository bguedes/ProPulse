"""The thin slice's endpoints (story 3.1), behind the first-run gate.

- ``POST /api/offers/{ref}/adapt`` adapts the current CV to one Offer now, synchronously;
  ``?force=true`` calls the model even for inputs already adapted. ``data`` is ``{"status",
  "cache_hit", "run_key", "display_no", "url", "tone_flags", "keyword_flags"}``, ``url`` being
  the package page, ``tone_flags`` the count of tone violations the stored CV carries (story
  3.5) and ``keyword_flags`` the count of matched keywords missing from its opening (3.6). It
  requires
  ``X-ProPulse-Client: cli``, like every state-changing route;
- ``POST /api/offers/{ref}/package`` is Copy Package (story 3.10A): it freezes the Offer's
  current package under one ``package_version`` (both CV files in the version's folder, the
  labelled block, an immutable snapshot) and returns :class:`PackageFrozen`: ``{"block",
  "host_path", "pdf_host_path", "package_version", "created"}``; the block names the version's
  ``.docx``, and ``created`` is ``false`` when the content equals the latest version's, which
  is reused. It never changes the Application's status. A rejection
  (stories 3.4, 3.6) is never exported: it answers ``language_check_failed`` when only the language
  check failed, ``claim_check_failed`` otherwise, the message naming each failed check. It requires
  ``X-ProPulse-Client: page`` (the package page's Copy button) or ``cli``, and refuses a
  ``Sec-Fetch-Site`` other than ``same-origin``, so another site cannot trigger an export;
- ``GET /offers/{ref}/package`` is the package page of :mod:`propulse.api.package_page`. It
  shows the block and where the file goes, or the rejection and its quoted claims, and writes
  nothing.

The work is done by a :class:`PackageService` the composition root injects. Errors use the
envelope: ``offer_not_hydrated``, ``offer_not_scored``, ``no_cv_imported``, ``not_adapted``,
``adaptation_stale``, ``claim_check_failed``, ``language_check_failed``,
``generation_running`` (a generation job of the Offer is queued or running: wait, then copy) and
``answers_stale`` (an asked answer shows a draft made for another language or other questions:
regenerate or edit the answers, then copy) (409, each naming its remedy; nothing is written),
``cost_cap_exceeded`` and ``adapt_failed`` (503; a rejection names the checks its last attempt
failed and the page that explains them), ``export_failed`` (500),
``store_unavailable`` (500: the snapshot could not be read or written), then those of
:mod:`propulse.api.offers`. A 500 the service did not already record is recorded as
``api.request_failed`` (its error type only). The page shows the same errors inline, with the
same HTTP status, except a rejection: the page's rejection view answers 200, while
``POST .../package`` answers it 409 ``claim_check_failed`` or ``language_check_failed``.
"""

from typing import Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from propulse.api import guard, offers
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    COST_CAP_EXCEEDED,
    FORBIDDEN_MESSAGE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    HTTP_UNAVAILABLE,
    Classified,
    ErrorTable,
    classify,
    error_responses,
    failure,
    ok,
    report_failure,
)
from propulse.api.envelope import Envelope
from propulse.api.offers import BAD_FLAG, BAD_REF, parse_flag, parse_ref
from propulse.api.package_page import (
    PAGE_HEADERS,
    render_package_page,
    render_rejection_page,
    render_unavailable_page,
)
from propulse.api.server import APP_URL
from propulse.domain.adaptation import Adaptation
from propulse.domain.offers import Offer
from propulse.pipeline.offer_package import Package, RejectedPackage
from propulse.pipeline.results import StageResult
from propulse.ports.errors import (
    AdaptationRejected,
    AdaptationStale,
    AnswersStale,
    ExportFailed,
    GenerationRunning,
    NotAdapted,
    OfferInputInvalid,
    OfferNotHydrated,
    OfferNotScored,
)

ADAPT_PATH: Final = "/api/offers/{ref}/adapt"
PACKAGE_PATH: Final = "/api/offers/{ref}/package"
PAGE_PATH: Final = "/offers/{ref}/package"
ADAPT_FAILED: Final = "adapt_failed"
EXPORT_FAILED: Final = "export_failed"
NOT_ADAPTED: Final = "not_adapted"
ADAPTATION_STALE: Final = "adaptation_stale"
CLAIM_CHECK_FAILED: Final = "claim_check_failed"
LANGUAGE_CHECK_FAILED: Final = "language_check_failed"
GENERATION_RUNNING: Final = "generation_running"
ANSWERS_STALE: Final = "answers_stale"
_EXPORT_MESSAGE: Final = "the adapted CV could not be exported: check the app's output"
ADAPT_DEGRADED_MESSAGE: Final = (
    "the adaptation was not run: the cost cap refused it; check the app's output, then run "
    "offer adapt again"
)
ADAPT_FAILED_MESSAGE: Final = (
    "the adaptation failed: check the app's output, then run offer adapt again"
)
PAGE_CLIENT: Final = "page"
PACKAGE_CLIENTS: Final = frozenset({CLIENT_VALUE, PAGE_CLIENT, APP_CLIENT_VALUE})
"""The CLI, the package page and the Brief's Copy Package button (story 3.10B)."""
CROSS_SITE_MESSAGE: Final = "the package is exported only from ProPulse's own page"

# The error codes of this slice, by exception type; anything else is the Offer routes' mapping.
ERRORS: Final[ErrorTable] = (
    (OfferNotHydrated, "offer_not_hydrated", HTTP_CONFLICT),
    (OfferNotScored, "offer_not_scored", HTTP_CONFLICT),
    (NotAdapted, NOT_ADAPTED, HTTP_CONFLICT),
    (AdaptationStale, ADAPTATION_STALE, HTTP_CONFLICT),
    (AdaptationRejected, CLAIM_CHECK_FAILED, HTTP_CONFLICT),
    (GenerationRunning, GENERATION_RUNNING, HTTP_CONFLICT),
    (AnswersStale, ANSWERS_STALE, HTTP_CONFLICT),
)


class PackageFrozen(BaseModel):
    """What Copy Package answers: the block to copy and the frozen version's files.

    Attributes:
        block: The labelled block, in the field list's order, ending with the CV's host path.
        host_path: The version's ``.docx``, on the host.
        pdf_host_path: The version's ``.pdf``, on the host.
        package_version: The version frozen, from 1 per Application.
        created: Whether this copy froze a new version; ``false`` when it reused the latest.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    block: str = Field(min_length=1)
    host_path: str = Field(min_length=1)
    pdf_host_path: str = Field(min_length=1)
    package_version: int = Field(ge=1)
    created: bool


class PackageFrozenEnvelope(Envelope[PackageFrozen]):
    """The envelope of ``POST /api/offers/{ref}/package``."""


PACKAGE_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)


class PackageService(Protocol):
    """What the endpoints need; ``propulse.pipeline.offer_package.OfferPackage`` has it."""

    def adapt(
        self, ref: UUID | int, *, force: bool = False
    ) -> tuple[Offer, StageResult[Adaptation]]:
        """Adapt the current CV to the Offer ``ref`` now."""
        ...

    def package(self, ref: UUID | int) -> Package:
        """Freeze the Offer's current package under one version, and answer it."""
        ...

    def preview(self, ref: UUID | int) -> Package | RejectedPackage:
        """The block of the current adaptation, or its rejection; nothing is written."""
        ...


def page_url(display_no: int) -> str:
    """The package page of Offer ``display_no`` on the serving app."""
    return APP_URL + PAGE_PATH.format(ref=display_no)


def classify_error(err: Exception) -> Classified:
    """The code, message and HTTP status of ``err``; an export failure leaks no message.

    A server-side failure the service did not already record (anything answered 500 but an
    export failure) is recorded here, by its type only, before it is answered.
    """
    if isinstance(err, ExportFailed):
        return EXPORT_FAILED, _EXPORT_MESSAGE, HTTP_ERROR
    if isinstance(err, AdaptationRejected) and err.language and not err.claims:
        return LANGUAGE_CHECK_FAILED, str(err), HTTP_CONFLICT
    code, message, status = classify(err, ERRORS + offers.ERRORS, offers.FALLBACK)
    server_side = status >= HTTP_ERROR
    if server_side:
        report_failure(code, err)
    return code, message, status


def _error(err: Exception) -> JSONResponse:
    """Map an error onto the envelope."""
    return failure(*classify_error(err))


def _adapt(service: PackageService, ref: UUID | int, *, force: bool) -> JSONResponse:
    try:
        offer, result = service.adapt(ref, force=force)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    if result.status == "degraded":
        return failure(COST_CAP_EXCEEDED, result.reason or ADAPT_DEGRADED_MESSAGE, HTTP_UNAVAILABLE)
    if result.status == "failed":
        return failure(ADAPT_FAILED, result.reason or ADAPT_FAILED_MESSAGE, HTTP_UNAVAILABLE)
    return ok(
        {
            "status": result.status,
            "cache_hit": result.cache_hit,
            "run_key": result.run_key,
            "display_no": offer.display_no,
            "url": page_url(offer.display_no),
            "tone_flags": 0 if result.artifact is None else len(result.artifact.tone_violations),
            "keyword_flags": (
                0 if result.artifact is None else len(result.artifact.missing_keywords)
            ),
        }
    )


def _package(service: PackageService, ref: UUID | int) -> JSONResponse:
    try:
        package = service.package(ref)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    frozen = PackageFrozen(
        block=package.block,
        host_path=package.host_path,
        pdf_host_path=package.pdf_host_path,
        package_version=package.version,
        created=package.created,
    )
    return ok(frozen.model_dump(mode="json"))


def _refused_origin(request: Request) -> JSONResponse | None:
    """Refuse a request without a client header, or sent from another site."""
    return guard.refused(
        request,
        PACKAGE_CLIENTS,
        header_message=FORBIDDEN_MESSAGE,
        site_message=CROSS_SITE_MESSAGE,
    )


def _page(service: PackageService, ref: str) -> HTMLResponse:
    parsed = parse_ref(ref)
    try:
        if parsed is None:
            raise OfferInputInvalid("ref", BAD_REF)
        package = service.preview(parsed)
    except Exception as err:  # every failure becomes an inline error; none leaks a message
        code, message, status = classify_error(err)
        html = render_unavailable_page(code, message)
        return HTMLResponse(html, status_code=status, headers=PAGE_HEADERS)
    if isinstance(package, RejectedPackage):
        html = render_rejection_page(package.offer, package.rejection)
        return HTMLResponse(html, headers=PAGE_HEADERS)
    html = render_package_page(
        package.offer,
        package.adaptation,
        package.block,
        package.host_path,
        package.pdf_host_path,
        version=package.version,
        created=package.created,
    )
    return HTMLResponse(html, headers=PAGE_HEADERS)


def build_package_router(service: PackageService) -> APIRouter:
    """Build the thin slice's routes around ``service``.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    @router.post(ADAPT_PATH)
    def adapt(request: Request, ref: str, force: str | None = None) -> JSONResponse:
        refusal = guard.refused(request, (CLIENT_VALUE,))
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return _error(OfferInputInvalid("ref", BAD_REF))
        forced = parse_flag(force)
        if forced is None:
            return _error(OfferInputInvalid("force", BAD_FLAG))
        return _adapt(service, parsed, force=forced)

    @router.post(PACKAGE_PATH, response_model=PackageFrozenEnvelope, responses=PACKAGE_ERRORS)
    def package(request: Request, ref: str) -> JSONResponse:
        refused = _refused_origin(request)
        if refused is not None:
            return refused
        parsed = parse_ref(ref)
        if parsed is None:
            return _error(OfferInputInvalid("ref", BAD_REF))
        return _package(service, parsed)

    @router.get(PAGE_PATH, response_class=HTMLResponse)
    def page(ref: str) -> HTMLResponse:
        return _page(service, ref)

    return router
