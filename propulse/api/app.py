"""The FastAPI application behind the first-run gate.

The app serves in one of two modes (:class:`propulse.api.gate.ServeMode`), named by the
composition root, never guessed from the report. In error mode (no store is open), until every
precondition is green, it serves only the gate page (``GET /``), the gate report
(``GET /api/gate``) and the health check (``GET /api/health``); every other route,
the CV endpoints of :mod:`propulse.api.cv`, the Offer endpoints of :mod:`propulse.api.offers`,
the criteria endpoints of :mod:`propulse.api.criteria` and the thin slice's endpoints and
package page of :mod:`propulse.api.package`, the mark route of :mod:`propulse.api.applications`
and the Watcher's endpoints of
:mod:`propulse.api.watcher`, the registry proposals of :mod:`propulse.api.employers` and
the cost meter's read of :mod:`propulse.api.cost` included,
answers 503
(``preconditions_failed`` for ``/api/*``, the gate page elsewhere). The gate and the services
are injected by the composition root, so this ring never imports an adapter.

In normal mode (story 2.8), ``GET /`` and ``/assets`` serve the built frontend whether the gate
is green or red, so the shell renders the first-run panels from ``GET /api/gate``. While red,
only the routes that call a model are refused, with 503 ``preconditions_failed``: exactly
``POST /api/offers/{ref}/score``, ``POST /api/offers/{ref}/adapt``,
``POST /api/offers/{ref}/generate`` (story 3.7, whose job endpoints of :mod:`propulse.api.jobs`
are otherwise read as usual) and ``POST /api/offers/{ref}/ensemble`` (story 4.1, whose latest
stored run, story 4.3, is otherwise read as usual). Every other
route answers as usual, so a dashboard already onboarded stays browsable while the local model
is down; the CV import stays open too (a down model fails the import itself). ``/api/health`` keeps
answering 503 while red.

Once the gate is green, ``GET /`` serves the built frontend (story 2.5), ``index.html`` from the
directory the root names, with a strict Content-Security-Policy, ``no-store`` and ``nosniff``;
its hashed bundles are served under ``/assets``, cached as immutable. A build is ``index.html``
plus an ``assets`` directory; without one (or with an unreadable ``index.html``), and whenever
the gate is red in error mode, ``/`` serves the gate page. The build is read once, when the app
is created: a rebuilt frontend is served only after ProPulse restarts. The settings routes of
:mod:`propulse.api.settings` sit behind the guard like every other route. There is no CORS: the
frontend is served from this origin.

Every route that needs the gate reads it through one cache: a single-flight lock, so N
simultaneous requests run the checks once, and a short TTL, ``GATE_TTL_SECONDS``, so a reload
re-runs them. In normal mode only the gate page, the gate report, the health check and the
model routes read it; every other route is let through without waiting on a probe. Checks never
run in the background. The gate page carries ``nosniff`` and a Content-Security-Policy that
allows its inline styles only.
"""

import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Final

from fastapi import FastAPI, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from propulse import observability
from propulse.api.applications import SubmissionService, build_applications_router
from propulse.api.auto_review import AutoReviewSource
from propulse.api.brief import BriefService, build_brief_router
from propulse.api.common import HTTP_OK, HTTP_UNAVAILABLE, NO_STORE, failure, ok
from propulse.api.cost import CostSource, build_cost_router
from propulse.api.criteria import CriteriaService, build_criteria_router
from propulse.api.cv import CvService, build_cv_router
from propulse.api.employers import (
    RegistryProposalService,
    UrlProposalService,
    build_employers_router,
)
from propulse.api.ensemble import (
    ENSEMBLE_ACTION,
    EnsembleOverrider,
    EnsembleRunner,
    build_ensemble_router,
)
from propulse.api.form_reading import FormReader, add_form_read_route
from propulse.api.gate import FirstRunSource, GateEnvelope, ServeMode, gate_data
from propulse.api.gate_page import render_gate_page
from propulse.api.hidden_offers import HiddenOfferService
from propulse.api.jobs import JobService, build_jobs_router
from propulse.api.offer_readiness import ReadinessSources
from propulse.api.offer_services import (
    AnswerViews,
    FieldListResolver,
    FieldValues,
    LatestJobs,
    OfferScoringService,
    OfferService,
    PostingMatchService,
    PrefillStateReader,
)
from propulse.api.offers import build_offers_router
from propulse.api.package import PackageService, build_package_router
from propulse.api.prefill import Prefiller, build_prefill_router
from propulse.api.sent_question import SentQuestionService, build_sent_question_router
from propulse.api.server import APP_URL
from propulse.api.settings import build_settings_router
from propulse.api.watcher import WatcherService, build_watcher_router
from propulse.domain.components import Component
from propulse.domain.preconditions import GateReport
from propulse.ports.settings import SettingsRepository

type Gate = Callable[[], GateReport]
type Next = Callable[[Request], Awaitable[Response]]

API_ROOT: Final = "/api"
API_PREFIX: Final = f"{API_ROOT}/"
PAGE_PATH: Final = "/"
GATE_PATH: Final = "/api/gate"
HEALTH_PATH: Final = "/api/health"
UNGUARDED: Final = frozenset({PAGE_PATH, GATE_PATH, HEALTH_PATH})
OFFERS_PREFIX: Final = "/api/offers/"
MODEL_ACTIONS: Final = frozenset({"score", "adapt", "generate", ENSEMBLE_ACTION})
"""The Offer actions that call a model: refused in normal mode while the gate is red."""
MODEL_METHOD: Final = "POST"
GATE_TTL_SECONDS: Final = 2.0
GATE_EVENT: Final = "app.gate_evaluated"
ALLOWED_HOSTS: Final = ("127.0.0.1", "localhost")
"""The ``Host`` values the app answers, any port: Compose publishes it on 127.0.0.1 only, so any
other host is a DNS-rebound page."""
TEST_HOSTS: tuple[str, ...] = ()
"""Hosts the unit tests add (``testserver``, ``TestClient``'s host); empty in production."""
PRECONDITIONS_FAILED: Final = "preconditions_failed"
PRECONDITIONS_MESSAGE: Final = (
    f"ProPulse is not ready: a first-run check did not pass; open {APP_URL}/"
)
FRONTEND_DIST: Final = Path(__file__).resolve().parents[2] / "frontend" / "dist"
INDEX_FILE: Final = "index.html"
ASSETS_DIR: Final = "assets"
ASSETS_PATH: Final = f"/{ASSETS_DIR}"
NOSNIFF: Final = {"X-Content-Type-Options": "nosniff"}
ASSET_HEADERS: Final = {**NOSNIFF, "Cache-Control": "public, max-age=31536000, immutable"}
SPA_CONTENT_SECURITY_POLICY: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SPA_HEADERS: Final = {
    **NO_STORE,
    **NOSNIFF,
    "Content-Security-Policy": SPA_CONTENT_SECURITY_POLICY,
    "Referrer-Policy": "no-referrer",
}
GATE_PAGE_CONTENT_SECURITY_POLICY: Final = (
    "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
GATE_PAGE_HEADERS: Final = {
    **NO_STORE,
    **NOSNIFF,
    "Content-Security-Policy": GATE_PAGE_CONTENT_SECURITY_POLICY,
}


def report_data(report: GateReport) -> dict[str, Any]:
    """Serialise ``report`` for the envelope's ``data``, without a first run (error mode)."""
    return gate_data(report).model_dump(mode="json")


def model_route(method: str, path: str) -> bool:
    """Whether ``method`` and ``path`` name a route that calls a model (normal mode, red gate).

    Exactly ``POST /api/offers/{ref}/score``, ``.../adapt`` and ``.../generate``; ``path`` is
    already normalised.
    """
    if method.upper() != MODEL_METHOD or not path.startswith(OFFERS_PREFIX):
        return False
    ref, _, action = path.removeprefix(OFFERS_PREFIX).partition("/")
    return bool(ref) and action in MODEL_ACTIONS


def normalise(path: str) -> str:
    """Drop trailing slashes, keeping ``/`` itself."""
    return path.rstrip("/") or "/"


def _unavailable() -> JSONResponse:
    return failure(PRECONDITIONS_FAILED, PRECONDITIONS_MESSAGE, HTTP_UNAVAILABLE)


def _page(report: GateReport) -> HTMLResponse:
    status = HTTP_OK if report.green else HTTP_UNAVAILABLE
    return HTMLResponse(render_gate_page(report), status_code=status, headers=GATE_PAGE_HEADERS)


def load_index(frontend: Path | None) -> str | None:
    """The built ``index.html`` in ``frontend``, read once, or ``None`` when there is no build.

    A build is ``index.html`` and an ``assets`` directory; an ``index.html`` that cannot be read
    or decoded counts as no build, so the gate page is served instead of a broken shell.
    """
    if frontend is None or not (frontend / ASSETS_DIR).is_dir():
        return None
    try:
        return (frontend / INDEX_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _mount_assets(app: FastAPI, frontend: Path | None) -> None:
    """Serve the built bundles under ``/assets`` when the build has them."""
    if frontend is not None and (frontend / ASSETS_DIR).is_dir():
        app.mount(ASSETS_PATH, StaticFiles(directory=frontend / ASSETS_DIR), name=ASSETS_DIR)


def emit_gate(report: GateReport) -> None:
    """Record the three outcomes as ``app.gate_evaluated``; no path and no URL."""
    observability.emit(
        GATE_EVENT,
        component=Component.API,
        level="info" if report.green else "warning",
        payload={result.precondition.value: result.outcome.value for result in report.results},
    )


def outcomes(report: GateReport) -> tuple[tuple[str, str], ...]:
    """Each precondition's outcome, in order: what a change of the gate is judged on."""
    return tuple((result.precondition.value, result.outcome.value) for result in report.results)


async def _through(request: Request, call_next: Next, path: str) -> Response:
    """Let the request through; a bundle under ``/assets`` gets its cache and nosniff headers."""
    response = await call_next(request)
    if path.startswith(ASSETS_PATH + "/"):
        response.headers.update(ASSET_HEADERS if response.status_code == HTTP_OK else NOSNIFF)
    return response


class CachedGate:
    """The gate behind a single-flight lock and a short TTL, shared by every route."""

    def __init__(
        self,
        gate: Gate,
        ttl: float,
        clock: Callable[[], float],
        on_change: Callable[[GateReport], None] | None = None,
    ) -> None:
        """Wrap ``gate``; a report is reused for ``ttl`` seconds of ``clock``.

        ``on_change`` is called with a new report whose outcomes differ from the previous
        report's; never for the first report, which the boot records itself.
        """
        self._gate = gate
        self._ttl = ttl
        self._clock = clock
        self._on_change = on_change
        self._lock = threading.Lock()
        self._report: GateReport | None = None
        self._at = 0.0

    def report(self) -> GateReport:
        """Return the cached report while it is fresh, otherwise run the gate once."""
        with self._lock:
            previous = self._report
            if previous is not None and self._clock() - self._at < self._ttl:
                return previous
            report = self._gate()
            self._report, self._at = report, self._clock()
            changed = previous is not None and outcomes(previous) != outcomes(report)
            if changed and self._on_change is not None:
                self._on_change(report)
            return report


def create_app(
    gate: Gate,
    *,
    cv: CvService | None = None,
    offers: OfferService | None = None,
    scoring: OfferScoringService | None = None,
    field_values: FieldValues | None = None,
    field_lists: FieldListResolver | None = None,
    form_reader: FormReader | None = None,
    prefill: Prefiller | None = None,
    prefill_states: PrefillStateReader | None = None,
    sent_questions: SentQuestionService | None = None,
    readiness: ReadinessSources | None = None,
    criteria: CriteriaService | None = None,
    package: PackageService | None = None,
    ensemble: EnsembleRunner | None = None,
    ensemble_overrides: EnsembleOverrider | None = None,
    jobs: JobService | None = None,
    latest_jobs: LatestJobs | None = None,
    answers: AnswerViews | None = None,
    posting_matches: PostingMatchService | None = None,
    registry_proposals: RegistryProposalService | None = None,
    url_proposals: UrlProposalService | None = None,
    hidden_offers: HiddenOfferService | None = None,
    auto_review: AutoReviewSource | None = None,
    brief: BriefService | None = None,
    submission: SubmissionService | None = None,
    watcher: WatcherService | None = None,
    settings: SettingsRepository | None = None,
    cost: CostSource | None = None,
    first_run: FirstRunSource | None = None,
    mode: ServeMode = ServeMode.ERROR,
    frontend: Path | None = None,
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
        field_values: Fills an Offer detail's field list from the confirmed CV (story 3.3);
            without it, the values are empty.
        field_lists: Resolves an Offer's field list, observed or anticipated (story 6.4);
            without it, the detail shows the anticipated list.
        form_reader: Reads an Offer's form on Bruno's request (story 6.4), whose route then
            sits with the Offer routes; without it, no read route.
        prefill: Pre-fills an Offer's form on Bruno's request (story 6.5), whose route then
            sits behind the guard; without it, no pre-fill route.
        prefill_states: Reads the detail's pre-fill readiness and latest outcome (story
            6.5); without it, both are ``null`` on the detail.
        sent_questions: ``Tu l'as envoyée ?`` (story 9.6): its re-read and its records, whose
            routes then sit behind the guard; without it, no such route.
        readiness: What the detail's generation readiness reads (story 9.1); without it, or
            without ``scoring``, ``generation_readiness`` is ``null`` on the detail.
        criteria: The criteria service, whose routes then sit behind the guard; none in error
            mode.
        package: The thin slice's service (story 3.1), whose routes and package page then sit
            behind the guard; none in error mode.
        ensemble: The Ensemble's service (stories 4.1 to 4.3), whose model route and latest
            run's read then sit behind the guard; none in error mode.
        ensemble_overrides: Bruno's choices over the Judge's pick (story 4.5), whose route
            then sits behind the guard beside the Ensemble's; without it, no override route.
        jobs: The generation jobs (story 3.7), whose routes then sit behind the guard; none
            in error mode.
        latest_jobs: Reads an Offer's latest generation job for its detail (story 3.7B);
            without it, the detail's ``job`` is ``null``.
        answers: The drafted answers merged with Bruno's edits, and the routes that store his
            edits (story 3.8); without it, the detail's ``answers`` is ``null``.
        posting_matches: The postings found on employers' sites and Bruno's answer to them
            (story 8.4b); without it, every Offer keeps its stored hydration.
        registry_proposals: The registry's proposals and Bruno's declarations (story 8.6a),
            whose routes then sit behind the guard; without it, no proposal route.
        url_proposals: A pasted apply URL's proposal and its one-click declaration
            (story 8.6b), whose routes sit with the registry proposals': given without
            ``registry_proposals``, it raises ``ValueError``.
        hidden_offers: The hidden Offers (quick fix QF-1): their listing, their count in the
            default listing's meta, and the unhide route behind the guard; without it, none.
        auto_review: The list's overnight-generation tags and pause (story 9.4); without it,
            no row is tagged.
        brief: Reads an Offer's Application Brief (story 3.9A), whose route then sits behind
            the guard; none in error mode.
        submission: Marks an Offer's Application submitted (story 3.11), whose route then
            sits behind the guard; none in error mode.
        watcher: The mailbox Watcher (story 2.3), whose routes then sit behind the guard;
            none in error mode.
        settings: Bruno's settings (story 2.5), whose routes then sit behind the guard; none
            in error mode.
        cost: The cost meter's source (story 2.7): the ledger, the cap and the gateway's
            refusal record, whose route then sits behind the guard; none in error mode.
        first_run: Where the gate report's ``first_run`` is read (story 2.8); read only in
            normal mode, and ``null`` without it.
        mode: ``normal`` once the store opened: the shell is served while the gate is red,
            and every route but the model-calling ones is let through; ``error`` (the default,
            and the only mode without a store) keeps the server-rendered gate page until the
            gate is green.
        frontend: The built frontend's directory (``index.html`` and ``assets``), served at
            ``/`` once the gate is green, or always in normal mode; none, or a directory
            without a build, serves the gate page there instead.
        ttl: How long a report is reused, in seconds; ``GATE_TTL_SECONDS`` by default.
        clock: A monotonic clock, in seconds; for tests.

    Returns:
        The application, with the gate page, the gate report, the health check and the guard.
    """
    cached = CachedGate(gate, GATE_TTL_SECONDS if ttl is None else ttl, clock)
    index = load_index(frontend)
    normal = mode is ServeMode.NORMAL
    app = FastAPI(title="ProPulse", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next: Next) -> Response:
        path = normalise(request.url.path)
        if path in UNGUARDED:
            return await call_next(request)
        # In normal mode only a model route needs the gate: the others never wait on a probe.
        if normal and not model_route(request.method, path):
            return await _through(request, call_next, path)
        report = await run_in_threadpool(cached.report)
        if report.green:
            return await _through(request, call_next, path)
        is_api = path == API_ROOT or path.startswith(API_PREFIX)
        return _unavailable() if is_api else _page(report)

    @app.get(PAGE_PATH, response_class=HTMLResponse)
    def page() -> HTMLResponse:
        report = cached.report()
        if index is not None and (report.green or normal):
            return HTMLResponse(index, headers=SPA_HEADERS)
        return _page(report)

    @app.get(GATE_PATH, response_model=GateEnvelope)
    def gate_report() -> JSONResponse:
        report = cached.report()
        state = first_run.read() if normal and first_run is not None else None
        data = gate_data(report, state).model_dump(mode="json")
        return ok(data)

    @app.get(HEALTH_PATH)
    def health() -> JSONResponse:
        if not cached.report().green:
            return _unavailable()
        return ok({"status": "ready"})

    if cv is not None:
        app.include_router(build_cv_router(cv))
    if offers is not None:
        router = build_offers_router(
            offers,
            scoring,
            field_values=field_values,
            jobs=latest_jobs,
            answers=answers,
            matches=posting_matches,
            hidden=hidden_offers,
            field_lists=field_lists,
            prefill_states=prefill_states,
            readiness=readiness,
            auto=auto_review,
        )
        if form_reader is not None:
            add_form_read_route(router, offers, form_reader, field_values=field_values)
        app.include_router(router)
    if url_proposals is not None and registry_proposals is None:
        raise ValueError("url_proposals needs registry_proposals: the routes share a router")
    if registry_proposals is not None:
        app.include_router(build_employers_router(registry_proposals, url_proposals))
    if brief is not None:
        app.include_router(build_brief_router(brief))
    if prefill is not None:
        app.include_router(build_prefill_router(prefill))
    if sent_questions is not None:
        app.include_router(build_sent_question_router(sent_questions))
    if criteria is not None:
        app.include_router(build_criteria_router(criteria))
    if package is not None:
        app.include_router(build_package_router(package))
    if ensemble is not None:
        app.include_router(build_ensemble_router(ensemble, ensemble_overrides))
    if submission is not None:
        app.include_router(build_applications_router(submission))
    if jobs is not None:
        app.include_router(build_jobs_router(jobs))
    if watcher is not None:
        app.include_router(build_watcher_router(watcher))
    if settings is not None:
        app.include_router(build_settings_router(settings))
    if cost is not None:
        app.include_router(build_cost_router(cost))
    _mount_assets(app, frontend)
    # Added last, so it runs first: a foreign Host is refused before the gate or any route.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[*ALLOWED_HOSTS, *TEST_HOSTS])
    return app
