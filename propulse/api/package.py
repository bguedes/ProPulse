"""The thin slice's endpoints (story 3.1), behind the first-run gate.

- ``POST /api/offers/{ref}/adapt`` adapts the current CV to one Offer now, synchronously;
  ``?force=true`` calls the model even for inputs already adapted. ``data`` is ``{"status",
  "cache_hit", "run_key", "display_no", "url"}``, ``url`` being the package page. It requires
  ``X-ProPulse-Client: cli``, like every state-changing route;
- ``POST /api/offers/{ref}/package`` exports the Offer's current adaptation to ``.docx`` and
  returns ``{"block", "host_path"}``: the file and the block come from one call. It requires
  ``X-ProPulse-Client: page`` (the package page's Copy button) or ``cli``, and refuses a
  ``Sec-Fetch-Site`` other than ``same-origin``, so another site cannot trigger an export;
- ``GET /offers/{ref}/package`` is the package page of :mod:`propulse.api.package_page`. It
  shows the block and where the file goes, and writes nothing.

The work is done by a :class:`PackageService` the composition root injects. Errors use the
envelope: ``offer_not_hydrated``, ``offer_not_scored``, ``no_cv_imported``, ``not_adapted``
and ``adaptation_stale`` (409, each naming its remedy), ``cost_cap_exceeded`` and
``adapt_failed`` (503), ``export_failed`` (500), then those of :mod:`propulse.api.offers`. A
500 the service did not already record is recorded as ``api.request_failed`` (its error type
only). The page shows the same errors inline, with the same HTTP status.
"""

from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse

from propulse import observability
from propulse.api.cv import CLIENT_HEADER, CLIENT_VALUE, FORBIDDEN_MESSAGE, NO_STORE
from propulse.api.offers import (
    COST_CAP_EXCEEDED,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_UNAVAILABLE,
    classify,
    parse_flag,
    parse_ref,
)
from propulse.api.package_page import (
    PAGE_HEADERS,
    render_package_page,
    render_unavailable_page,
)
from propulse.api.server import APP_URL
from propulse.domain.adaptation import Adaptation
from propulse.domain.components import Component
from propulse.domain.offers import Offer
from propulse.pipeline.offer_package import Package
from propulse.pipeline.results import StageResult
from propulse.ports.errors import (
    AdaptationStale,
    ExportFailed,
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
_BAD_REF: Final = "an Offer is named by its number or its UUID"
_BAD_FLAG: Final = "must be true or false"
_EXPORT_MESSAGE: Final = "the adapted CV could not be exported: check the app's output"
PAGE_CLIENT: Final = "page"
PACKAGE_CLIENTS: Final = frozenset({CLIENT_VALUE, PAGE_CLIENT})
FETCH_SITE_HEADER: Final = "Sec-Fetch-Site"
SAME_ORIGIN: Final = "same-origin"
CROSS_SITE_MESSAGE: Final = "the package is exported only from ProPulse's own page"
UNEXPECTED_EVENT: Final = "api.request_failed"

# The error codes of this slice, by exception type; anything else is the Offer routes' mapping.
ERRORS: Final[tuple[tuple[type[Exception], str, int], ...]] = (
    (OfferNotHydrated, "offer_not_hydrated", HTTP_CONFLICT),
    (OfferNotScored, "offer_not_scored", HTTP_CONFLICT),
    (NotAdapted, NOT_ADAPTED, HTTP_CONFLICT),
    (AdaptationStale, ADAPTATION_STALE, HTTP_CONFLICT),
    (ExportFailed, EXPORT_FAILED, HTTP_ERROR),
)


class PackageService(Protocol):
    """What the endpoints need; ``propulse.pipeline.offer_package.OfferPackage`` has it."""

    def adapt(
        self, ref: UUID | int, *, force: bool = False
    ) -> tuple[Offer, StageResult[Adaptation]]:
        """Adapt the current CV to the Offer ``ref`` now."""
        ...

    def package(self, ref: UUID | int) -> Package:
        """Export the Offer's current adaptation and assemble its block."""
        ...

    def preview(self, ref: UUID | int) -> Package:
        """The block of the current adaptation; nothing is written."""
        ...


def page_url(display_no: int) -> str:
    """The package page of Offer ``display_no`` on the serving app."""
    return APP_URL + PAGE_PATH.format(ref=display_no)


def _envelope(
    *, ok: bool, data: object = None, error: dict[str, str] | None = None
) -> dict[str, Any]:
    return {"ok": ok, "data": data, "error": error, "meta": {}}


def _failure(code: str, message: str, status: int) -> JSONResponse:
    body = _envelope(ok=False, error={"code": code, "message": message})
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def classify_error(err: Exception) -> tuple[str, str, int]:
    """The code, message and HTTP status of ``err``; an export failure leaks no message.

    A server-side failure the service did not already record (anything answered 500 but an
    export failure) is recorded here, by its type only, before it is answered.
    """
    for kind, code, status in ERRORS:
        if isinstance(err, kind):
            message = _EXPORT_MESSAGE if isinstance(err, ExportFailed) else str(err)
            return code, message, status
    code, message, status = classify(err)
    if status >= HTTP_ERROR:
        observability.emit(
            UNEXPECTED_EVENT,
            component=Component.API,
            level="error",
            status=code,
            payload=observability.describe_error(err),
        )
    return code, message, status


def _error(err: Exception) -> JSONResponse:
    """Map an error onto the envelope."""
    return _failure(*classify_error(err))


def _ok(data: object) -> JSONResponse:
    return JSONResponse(_envelope(ok=True, data=data), headers=NO_STORE)


def _adapt(service: PackageService, ref: UUID | int, *, force: bool) -> JSONResponse:
    try:
        offer, result = service.adapt(ref, force=force)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    if result.status == "degraded":
        return _failure(COST_CAP_EXCEEDED, result.reason or "", HTTP_UNAVAILABLE)
    if result.status == "failed":
        return _failure(ADAPT_FAILED, result.reason or "", HTTP_UNAVAILABLE)
    return _ok(
        {
            "status": result.status,
            "cache_hit": result.cache_hit,
            "run_key": result.run_key,
            "display_no": offer.display_no,
            "url": page_url(offer.display_no),
        }
    )


def _package(service: PackageService, ref: UUID | int) -> JSONResponse:
    try:
        package = service.package(ref)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    return _ok({"block": package.block.text(), "host_path": package.host_path})


def _refused_origin(request: Request) -> JSONResponse | None:
    """Refuse a request without a client header, or sent from another site."""
    if request.headers.get(CLIENT_HEADER) not in PACKAGE_CLIENTS:
        return _failure("forbidden", FORBIDDEN_MESSAGE, HTTP_FORBIDDEN)
    site = request.headers.get(FETCH_SITE_HEADER)
    if site is not None and site != SAME_ORIGIN:
        return _failure("forbidden", CROSS_SITE_MESSAGE, HTTP_FORBIDDEN)
    return None


def _page(service: PackageService, ref: str) -> HTMLResponse:
    parsed = parse_ref(ref)
    try:
        if parsed is None:
            raise OfferInputInvalid("ref", _BAD_REF)
        package = service.preview(parsed)
    except Exception as err:  # every failure becomes an inline error; none leaks a message
        code, message, status = classify_error(err)
        html = render_unavailable_page(code, message)
        return HTMLResponse(html, status_code=status, headers=PAGE_HEADERS)
    html = render_package_page(
        package.offer, package.adaptation, package.block.text(), package.host_path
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
        if request.headers.get(CLIENT_HEADER) != CLIENT_VALUE:
            return _failure("forbidden", FORBIDDEN_MESSAGE, HTTP_FORBIDDEN)
        parsed = parse_ref(ref)
        if parsed is None:
            return _error(OfferInputInvalid("ref", _BAD_REF))
        forced = parse_flag(force)
        if forced is None:
            return _error(OfferInputInvalid("force", _BAD_FLAG))
        return _adapt(service, parsed, force=forced)

    @router.post(PACKAGE_PATH)
    def package(request: Request, ref: str) -> JSONResponse:
        refused = _refused_origin(request)
        if refused is not None:
            return refused
        parsed = parse_ref(ref)
        if parsed is None:
            return _error(OfferInputInvalid("ref", _BAD_REF))
        return _package(service, parsed)

    @router.get(PAGE_PATH, response_class=HTMLResponse)
    def page(ref: str) -> HTMLResponse:
        return _page(service, ref)

    return router
