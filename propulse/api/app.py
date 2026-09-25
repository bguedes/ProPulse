"""The FastAPI application behind the first-run gate.

Until every precondition is green, the app serves only the gate page (``GET /``), the gate
report (``GET /api/gate``) and the health check (``GET /api/health``); every other route,
the CV endpoints of :mod:`propulse.api.cv`, the Offer endpoints of :mod:`propulse.api.offers`,
the criteria endpoints of :mod:`propulse.api.criteria` and the thin slice's endpoints and
package page of :mod:`propulse.api.package` and the Watcher's endpoints of
:mod:`propulse.api.watcher` included, answers 503
(``preconditions_failed`` for ``/api/*``, the gate page elsewhere). The gate and the services
are injected by the composition root, so this ring never imports an adapter.

Every route reads the gate through one cache: a single-flight lock, so N simultaneous requests
run the checks once, and a short TTL, ``GATE_TTL_SECONDS``, so a reload re-runs them. Checks
never run in the background.
"""

import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse

from propulse.api.criteria import CriteriaService, build_criteria_router
from propulse.api.cv import CvService, build_cv_router
from propulse.api.gate_page import render_gate_page
from propulse.api.offers import OfferScoringService, OfferService, build_offers_router
from propulse.api.package import PackageService, build_package_router
from propulse.api.server import APP_URL
from propulse.api.watcher import WatcherService, build_watcher_router
from propulse.domain.preconditions import GateReport

type Gate = Callable[[], GateReport]
type Next = Callable[[Request], Awaitable[Response]]

API_ROOT: Final = "/api"
API_PREFIX: Final = f"{API_ROOT}/"
PAGE_PATH: Final = "/"
GATE_PATH: Final = "/api/gate"
HEALTH_PATH: Final = "/api/health"
UNGUARDED: Final = frozenset({PAGE_PATH, GATE_PATH, HEALTH_PATH})
GATE_TTL_SECONDS: Final = 2.0
PRECONDITIONS_FAILED: Final = "preconditions_failed"
PRECONDITIONS_MESSAGE: Final = (
    f"ProPulse is not ready: a first-run check did not pass; open {APP_URL}/"
)
NO_STORE: Final = {"Cache-Control": "no-store"}
HTTP_OK: Final = 200
HTTP_UNAVAILABLE: Final = 503


def envelope(
    *,
    ok: bool,
    data: object = None,
    error: dict[str, str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the ``{ok, data, error, meta}`` response envelope."""
    return {"ok": ok, "data": data, "error": error, "meta": {} if meta is None else meta}


def report_data(report: GateReport) -> dict[str, Any]:
    """Serialise ``report`` for the envelope's ``data``: the checks and the hosted routes."""
    checks = [result.model_dump(mode="json") for result in report.results]
    hosted = [route.model_dump(mode="json") for route in report.hosted]
    return {"green": report.green, "checks": checks, "hosted": hosted}


def normalise(path: str) -> str:
    """Drop trailing slashes, keeping ``/`` itself."""
    return path.rstrip("/") or "/"


def _unavailable() -> JSONResponse:
    body = envelope(
        ok=False, error={"code": PRECONDITIONS_FAILED, "message": PRECONDITIONS_MESSAGE}
    )
    return JSONResponse(body, status_code=HTTP_UNAVAILABLE, headers=NO_STORE)


def _page(report: GateReport) -> HTMLResponse:
    status = HTTP_OK if report.green else HTTP_UNAVAILABLE
    return HTMLResponse(render_gate_page(report), status_code=status, headers=NO_STORE)


class CachedGate:
    """The gate behind a single-flight lock and a short TTL, shared by every route."""

    def __init__(self, gate: Gate, ttl: float, clock: Callable[[], float]) -> None:
        """Wrap ``gate``; a report is reused for ``ttl`` seconds of ``clock``."""
        self._gate = gate
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._report: GateReport | None = None
        self._at = 0.0

    def report(self) -> GateReport:
        """Return the cached report while it is fresh, otherwise run the gate once."""
        with self._lock:
            if self._report is not None and self._clock() - self._at < self._ttl:
                return self._report
            report = self._gate()
            self._report, self._at = report, self._clock()
            return report


def create_app(
    gate: Gate,
    *,
    cv: CvService | None = None,
    offers: OfferService | None = None,
    scoring: OfferScoringService | None = None,
    criteria: CriteriaService | None = None,
    package: PackageService | None = None,
    watcher: WatcherService | None = None,
    ttl: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build the app around ``gate``.

    Args:
        gate: Runs the three checks in order and returns the report; blocking, so it runs in
            the thread pool.
        cv: The CV import and claims service, whose routes then sit behind the guard; none
            in error mode, where no store is open.
        offers: The Offer service, whose routes then sit behind the guard; none in error
            mode.
        scoring: The scoring service the Offer routes serve Scores from; none in error mode.
        criteria: The criteria service, whose routes then sit behind the guard; none in error
            mode.
        package: The thin slice's service (story 3.1), whose routes and package page then sit
            behind the guard; none in error mode.
        watcher: The mailbox Watcher (story 2.3), whose routes then sit behind the guard;
            none in error mode.
        ttl: How long a report is reused, in seconds; ``GATE_TTL_SECONDS`` by default.
        clock: A monotonic clock, in seconds; for tests.

    Returns:
        The application, with the gate page, the gate report, the health check and the guard.
    """
    cached = CachedGate(gate, GATE_TTL_SECONDS if ttl is None else ttl, clock)
    app = FastAPI(title="ProPulse", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next: Next) -> Response:
        path = normalise(request.url.path)
        if path in UNGUARDED:
            return await call_next(request)
        report = await run_in_threadpool(cached.report)
        if report.green:
            return await call_next(request)
        is_api = path == API_ROOT or path.startswith(API_PREFIX)
        return _unavailable() if is_api else _page(report)

    @app.get(PAGE_PATH, response_class=HTMLResponse)
    def page() -> HTMLResponse:
        return _page(cached.report())

    @app.get(GATE_PATH)
    def gate_report() -> JSONResponse:
        body = envelope(ok=True, data=report_data(cached.report()))
        return JSONResponse(body, headers=NO_STORE)

    @app.get(HEALTH_PATH)
    def health() -> JSONResponse:
        if not cached.report().green:
            return _unavailable()
        return JSONResponse(envelope(ok=True, data={"status": "ready"}), headers=NO_STORE)

    if cv is not None:
        app.include_router(build_cv_router(cv))
    if offers is not None:
        app.include_router(build_offers_router(offers, scoring))
    if criteria is not None:
        app.include_router(build_criteria_router(criteria))
    if package is not None:
        app.include_router(build_package_router(package))
    if watcher is not None:
        app.include_router(build_watcher_router(watcher))
    return app
