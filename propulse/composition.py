"""Composition helpers of the root: the first-run gate and the serving services' wiring.

Like :mod:`propulse.main`, this module may construct concrete adapters (the import-linter
contract names both); nothing else may. It writes nothing to stderr: the root does.

The gate: keychain, local inference, then the CV location, a failure blocking the checks after it;
its report also lists the roles that leave the machine (story 2.12).
The services: the CV import (story 1.8), manual Offers (2.10), scoring (2.4): the Scorer
stage, the background worker that scores each stored Offer, and the criteria; and the thin
slice (3.1): the CV adaptation stage, the ``.docx`` export and the clipboard block; and the
mailbox Watcher (2.3): the read-only IMAP mailbox, the LinkedIn digest parser, the discover
stage, whose new Offers join the Scorer's queue, and its schedule; and Bruno's settings and the
built frontend (2.5); and the cost meter's read (2.7): the ledger, the pricing's cap and the
gateway meter's refusal record; and the generation jobs (3.7): their store, the runner of their
stages and the one worker that runs them; and the drafted answers (3.8): the answers stage, its
drafts, and Bruno's edits beside them; and the Application Brief's read (3.9A); and resolution
(8.3b): the careers fetcher over the employer registry, the resolve stage and its worker, fed by
the Scorer's ``on_scored`` hook, the read of the top candidate's posting (8.4a), and the careers
health each read appends and the Watcher state lists (8.5); and the Ensemble (4.1), bound to
the adaptation stage through the ``CandidateSource`` port, its Judge on the gateway and its runs
stored (4.3), behind its routes and, with ``PROPULSE_ENSEMBLE`` on, after the baseline in
generation's adapt step, its winner adopted (4.3b); and form driving (6.1): the host
companion's form driver through its loopback client, audited, which no route uses yet; and
overnight generation (9.4): after each Watcher run settles (scheduled, or the catch-up at
boot), the automatic jobs, and the morning list's tags and pause. This module
and :mod:`propulse.main` are the only importers of :mod:`propulse.ensemble` (AD-12).
"""

import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Final
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI

from propulse import observability
from propulse.adapters.careers import (
    HttpCareersFetcher,
    board_name,
    careers_cache_dir,
    index_employer,
    probe_board,
    read_posting,
    search_workday,
)
from propulse.adapters.driver import CompanionFormDriver, CompanionStatusClient
from propulse.adapters.export import FileExporter, host_path, on_host
from propulse.adapters.llm.probe import (
    LMSTUDIO_PROBE_PATHS,
    OLLAMA_PROBE_PATHS,
    ProbeResult,
    probe_origin,
)
from propulse.adapters.llm.projection import CostProjection
from propulse.adapters.mailbox.imap import ImapMailbox, tls_connect
from propulse.adapters.mailbox.linkedin_digest import LinkedInDigestParser
from propulse.adapters.render.docx import render_docx
from propulse.adapters.render.extract import extract_text
from propulse.adapters.render.inbox import AMBIGUOUS, Inbox, cv_candidates, resolve_cv_source
from propulse.adapters.render.pdf import render_pdf
from propulse.adapters.scheduler import WatcherScheduler
from propulse.adapters.store import (
    StoreAdaptations,
    StoreAnswerDrafts,
    StoreAnswerEdits,
    StoreApplications,
    StoreApplicationTransitions,
    StoreAuditSecret,
    StoreCareersHealth,
    StoreCostLedger,
    StoreCriteria,
    StoreEmployerRegistry,
    StoreEnsembleFallbacks,
    StoreEnsembleOverrides,
    StoreEnsembleRuns,
    StoreHiddenOffers,
    StoreInputs,
    StoreJobs,
    StoreMatchHydrations,
    StoreObservedForms,
    StoreOffers,
    StorePackageSnapshots,
    StorePostingMatches,
    StorePostingReads,
    StorePrefills,
    StoreRejections,
    StoreResolutions,
    StoreScores,
    StoreSessions,
    StoreSettings,
    StoreWatcherRuns,
)
from propulse.api import app as api_app
from propulse.api.auto_review import AutoReviewSource
from propulse.api.cost import CostSource, RefusalRecord
from propulse.api.gate import FirstRunSource, ServeMode
from propulse.api.offer_readiness import ReadinessSources
from propulse.api.package import page_url
from propulse.config.careers import CareersConfig
from propulse.config.hosted import (
    HasKey,
    first_hosted_role,
    hosted_routes,
    key_presence,
    missing_keys,
)
from propulse.config.models import ModelConfig, chain_version
from propulse.config.pricing import Pricing
from propulse.config.settings import LMSTUDIO_BASE_URL_VAR, OLLAMA_BASE_URL_VAR, Settings
from propulse.config.watcher import WatcherConfig
from propulse.domain.auto_generation import AutoPause, AutoReview
from propulse.domain.brief import is_local_host
from propulse.domain.careers import DegradedSource, in_registry
from propulse.domain.clear_match import ClearMatchRule
from propulse.domain.components import Component
from propulse.domain.cost import month_of
from propulse.domain.cv import CvDocument
from propulse.domain.employers import (
    EMPTY_REGISTRY,
    Employer,
    EmployerRegistry,
    RegistryLike,
    registry_now,
)
from propulse.domain.ensemble import ADAPTER_ROLES, EnsembleAdapter
from propulse.domain.ensemble_record import EnsembleRecord
from propulse.domain.jobs import ANSWERS_ONLY, StageName
from propulse.domain.llm import LlmRole, Provider
from propulse.domain.offers import Offer, OfferHydration
from propulse.domain.postings import PostingRead
from propulse.domain.preconditions import (
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    evaluate,
)
from propulse.domain.registry_proposals import Denylist, ProbeLimits
from propulse.domain.resolution import ResolutionAttempt
from propulse.domain.scorable import text_hash
from propulse.ensemble import Ensemble
from propulse.ensemble.service import EnsembleService
from propulse.pipeline.answer_book import AnswerBook
from propulse.pipeline.auto_generation import AutoGeneration, AutoSettings
from propulse.pipeline.brief import BriefReader
from propulse.pipeline.cv_import import CvImportStage
from propulse.pipeline.cv_inputs import CvInputsService
from propulse.pipeline.ensemble_adoption import EnsembleAdapt
from propulse.pipeline.ensemble_override import EnsembleOverrides
from propulse.pipeline.field_list import FieldListValues
from propulse.pipeline.field_lists import FieldLists
from propulse.pipeline.field_reading import FieldReading
from propulse.pipeline.form_driving import FormDriving
from propulse.pipeline.generation import (
    GenerationService,
    GenerationWorker,
    JobRunner,
    StageRun,
    adapt_stage,
    answers_stage,
)
from propulse.pipeline.hidden_offers import HiddenOfferService
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_package import OfferPackage
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.pipeline.posting_match import PostingMatches
from propulse.pipeline.posting_url import PostingUrlReader, RunHook
from propulse.pipeline.prefill import Prefill, PrefillStates
from propulse.pipeline.prefill_flow import LockedReading, PrefillFlow
from propulse.pipeline.registry import LiveRegistry
from propulse.pipeline.registry_probe import RegistryProber
from propulse.pipeline.registry_proposals import RegistryProposals
from propulse.pipeline.resolution import ResolutionWorker, Resolver, ResolveStage
from propulse.pipeline.review_tags import ReviewTags
from propulse.pipeline.scoring_worker import ScoringWorker
from propulse.pipeline.sent_question import SentQuestions
from propulse.pipeline.stages.adapt import AdaptStage
from propulse.pipeline.stages.answers import AnswersStage
from propulse.pipeline.stages.discover import DiscoverStage
from propulse.pipeline.stages.score import ScoreStage
from propulse.pipeline.submission import Submission
from propulse.pipeline.url_proposals import UrlProposals
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.careers import CareersFetcher
from propulse.ports.cost import CostLedger, CostProjector
from propulse.ports.ensemble import EnsembleFallbackRepository, EnsembleRunRepository
from propulse.ports.llm import LLMGateway
from propulse.ports.packages import PackageSnapshotRepository
from propulse.ports.settings import SettingsRepository

CONTAINER_PATH_LABEL: Final = " (a path inside the container)"
PACKAGE_NAME: Final = "propulse"
UNKNOWN_VERSION: Final = "0+unknown"
KEYCHAIN_RESOLVED: Final = "PROPULSE_DB_KEY, from the propulse/db-key keychain item"
STOP_FAILED_EVENT: Final = "app.stop_failed"

type Probe = Callable[[str, Sequence[str], Sequence[str]], ProbeResult]
"""Probes one local server on its listing paths for the models it must list."""
type Gate = Callable[[], GateReport]
type CvVersion = Callable[[], int | None]
type Ready = Callable[[], bool]
type Stop = Callable[[], None]


def stop_quietly(stop: Stop) -> None:
    """Run one background job's stop; a failure is recorded, never raised."""
    try:
        stop()
    except Exception as err:  # the other stops must still run
        observability.emit(
            STOP_FAILED_EVENT,
            component=Component.LAUNCHER,
            level="error",
            status="failed",
            payload=observability.describe_error(err),
        )


def keychain_check(remedy: str | None) -> CheckResult:
    """The keychain result: ``pass`` when ``remedy`` is ``None``, otherwise ``fail``."""
    return CheckResult(
        precondition=Precondition.KEYCHAIN,
        outcome=CheckOutcome.PASS if remedy is None else CheckOutcome.FAIL,
        resolved=KEYCHAIN_RESOLVED,
        remedy=remedy,
    )


def _no_cv_version() -> int | None:
    return None


def _cv_location(settings: Settings, cv_version: CvVersion = _no_cv_version) -> CheckResult:
    """Pass when the CV file exists, or when a CV version was imported into the store.

    Both inbox CVs at once fail with the import's own remedy, since the import refuses them.
    """
    path = resolve_cv_source(settings)
    resolved = host_path(settings, path)
    candidates = cv_candidates(settings)
    if len(candidates) > 1 and all(candidate.is_file() for candidate in candidates):
        return CheckResult(
            precondition=Precondition.CV_LOCATION,
            outcome=CheckOutcome.FAIL,
            resolved=resolved,
            remedy=AMBIGUOUS,
        )
    if path.is_file():
        return CheckResult(
            precondition=Precondition.CV_LOCATION, outcome=CheckOutcome.PASS, resolved=resolved
        )
    version = cv_version()
    if version is not None:
        return CheckResult(
            precondition=Precondition.CV_LOCATION,
            outcome=CheckOutcome.PASS,
            resolved=f"CV version {version} imported",
        )
    label = "" if on_host(settings, path) else CONTAINER_PATH_LABEL
    alternative = "" if len(candidates) == 1 else " (or cv.pdf beside it)"
    return CheckResult(
        precondition=Precondition.CV_LOCATION,
        outcome=CheckOutcome.FAIL,
        resolved=resolved,
        remedy=(
            f"put your master CV at {resolved}{alternative}{label}, or point "
            "PROPULSE_CV_SOURCE at it"
        ),
    )


@dataclass(frozen=True)
class LocalServer:
    """How the gate reaches one local provider's server.

    Attributes:
        url: Reads its base URL from the settings.
        variable: The environment variable that sets it, for the remedy.
        paths: The listing paths that prove it answers.
        advice: What to do when it does not answer, for the remedy.
        missing: What to do when models are not in its listing; ``{models}`` names them.
        unreadable: What to do when its listing cannot be read.
    """

    url: Callable[[Settings], str]
    variable: str
    paths: tuple[str, ...]
    advice: str
    missing: str
    unreadable: str


LOCAL_SERVERS: Final[Mapping[Provider, LocalServer]] = {
    Provider.OLLAMA: LocalServer(
        lambda settings: settings.ollama_base_url,
        OLLAMA_BASE_URL_VAR,
        OLLAMA_PROBE_PATHS,
        f"start Ollama on the host, or set {OLLAMA_BASE_URL_VAR}",
        "Ollama does not list {models}: pull each with `ollama pull <model>`, or edit "
        "models.toml to a model `ollama list` shows",
        f"Ollama's model listing could not be read: check that {OLLAMA_BASE_URL_VAR} points "
        "at Ollama",
    ),
    Provider.LMSTUDIO: LocalServer(
        lambda settings: settings.lmstudio_base_url,
        LMSTUDIO_BASE_URL_VAR,
        LMSTUDIO_PROBE_PATHS,
        f"start LM Studio's local server on the host, or set {LMSTUDIO_BASE_URL_VAR}, or set "
        'provider = "ollama" in models.toml to use Ollama instead',
        "LM Studio does not list {models}: download each in LM Studio, or edit models.toml to "
        "an identifier LM Studio lists",
        f"LM Studio's model listing could not be read: check that {LMSTUDIO_BASE_URL_VAR} "
        "points at LM Studio's local server",
    ),
}
NO_LOCAL_PROVIDER: Final = "no local model in models.toml"
URL_SEPARATOR: Final = ", "
REMEDY_SEPARATOR: Final = "; also "
NOT_A_URL: Final = "{variable} (not an http(s) URL)"
NOT_A_URL_REMEDY: Final = (
    "{variable} is not an http(s) URL: set it to the server's address on the host, such as "
    "http://host.docker.internal:<port>"
)
LOOPBACK_REMEDY: Final = (
    "inside the container localhost is the container: in {variable}, use host.docker.internal "
    "in place of {host}"
)
DOCKER_HOST: Final = "host.docker.internal"


def check_local_servers(servers: Mapping[Provider, LocalServer]) -> None:
    """Refuse a table that misses a local provider, so boot never meets a ``KeyError``.

    Raises:
        RuntimeError: A local :class:`Provider` has no entry; it names the provider.
    """
    missing = [p.value for p in Provider if p.is_local and p not in servers]
    if missing:
        raise RuntimeError(f"no local server entry for provider {', '.join(missing)}")


check_local_servers(LOCAL_SERVERS)


def _shown(server: LocalServer, url: str) -> str:
    """What is shown of ``url``: its scheme, host and port only, never a path or credentials."""
    origin = probe_origin(url)
    return NOT_A_URL.format(variable=server.variable) if origin is None else str(origin)


def _local_urls(settings: Settings, local: Sequence[Provider]) -> str:
    """Every local server's URL, in probing order; what an unexpected failure resolves to."""
    servers = [LOCAL_SERVERS[provider] for provider in local]
    urls = [_shown(server, server.url(settings)) for server in servers]
    return URL_SEPARATOR.join(urls) or NO_LOCAL_PROVIDER


def _local_models(routing: ModelConfig, provider: Provider) -> tuple[str, ...]:
    """Every model the rows on ``provider`` name, once each, in ``models.toml`` order."""
    return tuple(dict.fromkeys(r.model for r in routing.rows.values() if r.provider is provider))


def _server_failure(server: LocalServer, url: str, result: ProbeResult) -> str | None:
    """The remedy for one server's probe, or ``None`` when it is ready.

    ``url`` is shown as its origin; a URL that is not http(s), and a loopback host that did
    not answer (inside the container, that is the container itself), get their own remedy.
    """
    origin = probe_origin(url)
    if origin is None:
        return NOT_A_URL_REMEDY.format(variable=server.variable)
    url = str(origin)
    if not result.answered and is_local_host(origin.host) and origin.host != DOCKER_HOST:
        loopback = LOOPBACK_REMEDY.format(variable=server.variable, host=origin.host)
        return f"{loopback}; ProPulse tried {url}"
    if not result.answered:
        return f"{server.advice}; ProPulse tried {url}"
    if result.unreadable:
        return f"{server.unreadable}; ProPulse tried {url}"
    if result.missing:
        missing = server.missing.format(models=URL_SEPARATOR.join(result.missing))
        return f"{missing}; ProPulse tried {url}"
    return None


def _local_inference(
    settings: Settings, probe: Probe, local: Mapping[Provider, Sequence[str]]
) -> CheckResult:
    """Pass when every local server ``models.toml`` routes to answers and lists its models.

    Every routed server is probed, in order, for every model its rows name (presence only);
    ``resolved`` lists every URL tried and the remedy names each server that did not answer,
    whose listing could not be read, or that does not list a model.
    """
    tried: list[str] = []
    failures: list[str] = []
    for provider, models in local.items():
        server = LOCAL_SERVERS[provider]
        url = server.url(settings)
        tried.append(_shown(server, url))
        failure = _server_failure(server, url, probe(url, server.paths, models))
        if failure is not None:
            failures.append(failure)
    resolved = URL_SEPARATOR.join(tried) or NO_LOCAL_PROVIDER
    if failures:
        return CheckResult(
            precondition=Precondition.LOCAL_INFERENCE,
            outcome=CheckOutcome.FAIL,
            resolved=resolved,
            remedy=REMEDY_SEPARATOR.join(failures),
        )
    return CheckResult(
        precondition=Precondition.LOCAL_INFERENCE, outcome=CheckOutcome.PASS, resolved=resolved
    )


def hosted_keys(
    settings: Settings, routing: ModelConfig, environ: Mapping[str, str] | None = None
) -> HasKey:
    """Whether a hosted row's key reached this process.

    Anthropic's is the settings' key; an endpoint's is ``PROPULSE_LLM_KEY_<ENDPOINT>`` in
    ``environ``, the process environment by default.
    """
    anthropic = settings.anthropic_api_key
    return key_presence(
        routing,
        anthropic_key=None if anthropic is None else anthropic.get_secret_value(),
        environ=os.environ if environ is None else environ,
    )


def missing_key_lines(
    settings: Settings, routing: ModelConfig, environ: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """One refusal line per role whose own hosted row has no key; empty when none is missing.

    Empty too when the keychain step failed (no database key, or a keychain status): the
    companion then read no provider key, and the keychain error page must be served instead.
    """
    if settings.db_key is None or settings.keychain_status is not None:
        return ()
    return missing_keys(routing, hosted_keys(settings, routing, environ))


def build_gate(
    settings: Settings,
    keychain: CheckResult,
    probe: Probe,
    *,
    routing: ModelConfig,
    cv_version: CvVersion = _no_cv_version,
    environ: Mapping[str, str] | None = None,
    collector: str | None = None,
) -> Gate:
    """Build the gate: the keychain result settled at boot, then the checks that re-run.

    Args:
        settings: The settings.
        keychain: The keychain result.
        probe: Probes one local inference server on the given listing paths for its models.
        routing: The validated model routing: which local servers to probe, and which roles
            leave the machine.
        cv_version: The latest imported CV version, or ``None``; none without a store.
        environ: Where the endpoint keys are read; the process environment by default.
        collector: What the running tracing session names (story 4.8); ``None`` when
            tracing is off, or failed to start.

    Returns:
        A callable that evaluates the three checks in order, afresh on every call; each
        report carries the roles that leave the machine and the trace collector, settled
        here once.
    """
    local = {provider: _local_models(routing, provider) for provider in routing.local_providers()}
    hosted = hosted_routes(routing, hosted_keys(settings, routing, environ))
    checks = {
        Precondition.KEYCHAIN: lambda: keychain,
        Precondition.CV_LOCATION: _guarded(
            Precondition.CV_LOCATION, lambda: _cv_location(settings, cv_version)
        ),
        Precondition.LOCAL_INFERENCE: _guarded(
            Precondition.LOCAL_INFERENCE,
            lambda: _local_inference(settings, probe, local),
            resolved=_local_urls(settings, tuple(local)),
        ),
    }
    return lambda: evaluate(checks, hosted, collector)


def _guarded(
    precondition: Precondition, check: Callable[[], CheckResult], *, resolved: str = "unknown"
) -> Callable[[], CheckResult]:
    """Turn an exception raised by ``check`` into ``fail``, naming only the exception type."""

    def run() -> CheckResult:
        try:
            return check()
        except Exception as err:  # the message could carry a path or content: type only
            return CheckResult(
                precondition=precondition,
                outcome=CheckOutcome.FAIL,
                resolved=resolved,
                remedy=(
                    f"the {precondition.value} check raised {type(err).__name__}: fix the "
                    "cause, then check again"
                ),
            )

    return run


def shared_gate(gate: Gate) -> Gate:
    """``gate`` behind the app's single-flight cache and TTL, for every reader in the process.

    The app and both background jobs read the same cache, so a busy Scorer never probes more
    often than the TTL the app uses. Each later change of the outcomes is recorded as
    ``app.gate_evaluated``; the first report is the boot's to record.
    """
    ttl = api_app.GATE_TTL_SECONDS
    return api_app.CachedGate(gate, ttl, time.monotonic, on_change=api_app.emit_gate).report


def watcher_ready(gate: Gate) -> Ready:
    """The scheduled Watcher's readiness: the keychain check alone (retro A4).

    The Watcher reads the mailbox and writes Offers: it calls no model and reads no CV, so a
    down local server or a missing CV never skips a scheduled pull.
    """
    return lambda: gate().passed(Precondition.KEYCHAIN)


def generator_ready(gate: Gate) -> Ready:
    """The generation worker's readiness: the whole gate, as ``POST .../generate`` requires.

    A job resumed at boot while a check fails waits for it instead of failing its stage.
    """
    return lambda: gate().green


def scorer_ready(
    gate: Gate,
    settings: Settings,
    *,
    routing: ModelConfig,
    cv_version: CvVersion,
    clock: Callable[[], float] = time.monotonic,
) -> Ready:
    """The background Scorer's readiness (retro A4), read from the shared ``gate``.

    With the ``SCORER`` role's own row (not its fallback) on a local server, the full gate: a
    hosted fallback must never carry every call off the machine while that server is down; the
    gate probes every local server a role uses, as before A4. With it on a hosted model, the
    keychain and the CV only. While local inference fails, the shared report leaves the CV
    check blocked, so the Scorer runs that check itself, behind the app's TTL: it then runs at
    most once per TTL, as the shared cache runs it while local inference passes.
    """
    if routing.for_role(LlmRole.SCORER).provider.is_local:
        return lambda: gate().green
    cv_check = _guarded(Precondition.CV_LOCATION, lambda: _cv_location(settings, cv_version))
    cv_passed: list[tuple[float, bool]] = []  # the last own CV result and when; worker-only

    def own_cv() -> bool:
        now = clock()
        if not cv_passed or now - cv_passed[0][0] >= api_app.GATE_TTL_SECONDS:
            cv_passed[:] = [(now, cv_check().outcome is CheckOutcome.PASS)]
        return cv_passed[0][1]

    def ready() -> bool:
        report = gate()
        if not report.passed(Precondition.KEYCHAIN):
            return False
        if report.passed(Precondition.LOCAL_INFERENCE):
            return report.passed(Precondition.CV_LOCATION)
        return own_cv()

    return ready


@dataclass(frozen=True)
class Services:
    """What the serving app is built from, once the store is open.

    Attributes:
        cv: The CV import and claims service.
        offers: The manual Offer service; a created Offer is queued for scoring.
        scoring: The Scores, the default queue and the criteria.
        worker: The background Scorer; started and stopped by the root.
        cv_version: The latest imported CV version, for the gate.
        package: The CV adaptation, its export and its clipboard block.
        generation: Starts the generation jobs and reads them back (story 3.7).
        generator: The generation worker; started and stopped by the root.
        field_values: Fills an Offer detail's expected field list from the confirmed CV.
        answers: The drafted answers merged with Bruno's edits, and his edits (story 3.8).
        brief: Reads an Offer's Application Brief from the store (story 3.9A).
        submission: Marks an Offer's Application submitted, on Bruno's action (story 3.11).
        settings: Bruno's settings, the colour mode among them.
        frontend: The built frontend's directory, served at ``/`` (the first-run panels while
            the gate is red, the dashboard once it is green).
        discover: The mailbox Watcher's stage; ``None`` when no Watcher settings were given.
        watcher: The Watcher's settings, for its schedule; ``None`` likewise.
        cost: The cost meter's source; ``None`` when no pricing and meter were given.
        resolver: The resolution worker (story 8.3b); started and stopped by the root.
        posting_matches: The postings found on employers' sites and Bruno's answer to them
            (story 8.4b); ``None`` without careers settings.
        ensemble: The Ensemble's demo service (story 4.1); ``None`` without its budgets.
        ensemble_overrides: Bruno's choices over the Judge's pick (story 4.5); ``None``
            without the Ensemble's budgets.
        form_driving: The host companion's form driver, audited (story 6.1).
        field_lists: The one resolver of an Offer's field list: observed when a read of its
            form is stored, else anticipated (story 6.4); ``None`` without a store.
        form_reader: Reads an Offer's form on Bruno's request and stores the observed list
            (story 6.4); ``None`` without a store.
        prefill: One ``Pré-remplir`` press: reads an Offer's form, then freezes its package
            and pre-fills the form from that snapshot, or stops for the new questions' drafting
            (stories 6.5, 9.5), on Bruno's request; ``None`` without a store.
        prefill_states: An Offer's pre-fill readiness and latest outcome, for its detail
            (story 6.5); ``None`` without a store.
        sent_questions: ``Tu l'as envoyée ?`` once a handed-over window closed (story 9.6);
            ``None`` without a store.
        registry_proposals: The registry's proposals and Bruno's declarations (story 8.6a);
            ``None`` without careers settings.
        url_proposals: A pasted apply URL's proposal and its one-click declaration (story
            8.6b); ``None`` without careers settings.
        hidden_offers: The Offers hidden as digest chrome, listed apart and shown again on
            Bruno's word (quick fix QF-1); ``None`` without a store.
        auto: Overnight generation (story 9.4): run after each scheduled Watcher run;
            ``None`` without a store.
        auto_review: The morning list's tags and pause (story 9.4); ``None`` likewise.
    """

    cv: CvInputsService
    offers: ManualOfferService
    scoring: OfferScoring
    worker: ScoringWorker
    cv_version: CvVersion
    package: OfferPackage
    generation: GenerationService
    generator: GenerationWorker
    field_values: FieldListValues
    answers: AnswerBook
    brief: BriefReader
    submission: Submission
    settings: SettingsRepository
    frontend: Path | None = field(default_factory=lambda: api_app.FRONTEND_DIST)
    discover: DiscoverStage | None = None
    watcher: WatcherConfig | None = None
    cost: CostSource | None = None
    resolver: ResolutionWorker | None = None
    posting_matches: PostingMatches | None = None
    ensemble: EnsembleService | None = None
    ensemble_overrides: EnsembleOverrides | None = None
    form_driving: FormDriving | None = None
    registry_proposals: RegistryProposals | None = None
    url_proposals: UrlProposals | None = None
    hidden_offers: HiddenOfferService | None = None
    field_lists: FieldLists | None = None
    form_reader: LockedReading | None = None
    prefill: PrefillFlow | None = None
    prefill_states: PrefillStates | None = None
    sent_questions: SentQuestions | None = None
    auto: AutoGeneration | None = None
    auto_review: AutoReviewSource | None = None

    def start_resolver(self) -> Callable[[], None]:
        """Start the resolution worker, if any; return what stops it (a no-op without one)."""
        if self.resolver is None:
            return _no_stop
        self.resolver.start()
        return self.resolver.stop

    def app(self, gate: Gate) -> FastAPI:
        """The app around ``gate``, serving every service, in normal mode (story 2.8).

        The shell is served while the gate is red, and the gate report carries the first run:
        the latest CV version and whether the welcome line was shown.
        """
        return api_app.create_app(
            gate,
            cv=self.cv,
            offers=self.offers,
            scoring=self.scoring,
            field_values=self.field_values,
            field_lists=self.field_lists,
            form_reader=self.form_reader,
            prefill=self.prefill,
            prefill_states=self.prefill_states,
            sent_questions=self.sent_questions,
            readiness=ReadinessSources(
                cv_present=lambda: self.cv_version() is not None, score_failed=self.worker.failed
            ),
            criteria=self.scoring,
            package=self.package,
            ensemble=self.ensemble,
            ensemble_overrides=self.ensemble_overrides,
            jobs=self.generation,
            latest_jobs=self.generation,
            answers=self.answers,
            posting_matches=self.posting_matches,
            registry_proposals=self.registry_proposals,
            url_proposals=self.url_proposals,
            hidden_offers=self.hidden_offers,
            auto_review=self.auto_review,
            brief=self.brief,
            submission=self.submission,
            watcher=self.discover,
            settings=self.settings,
            cost=self.cost,
            first_run=FirstRunSource(self.cv_version, self.settings),
            mode=ServeMode.NORMAL,
            frontend=self.frontend,
        )

    def start_watcher(self, ready: Ready) -> Stop:
        """Start the Watcher's schedule, which runs only while ``ready``; return its stop.

        When the last completed fetch is missing or older than 12 hours, one run is also
        queued at once, through the same readiness, in the scheduler's thread (review H21).
        After each run, the catch-up included, overnight generation waits in a thread of its
        own for the run to settle and queues its automatic jobs (story 9.4); the stop asks it
        to stop and joins it, bounded. Without a Watcher, nothing starts, overnight generation
        included, and the stop does nothing.
        """
        discover, config, auto = self.discover, self.watcher, self.auto
        if discover is None or config is None:
            return _nothing

        def run() -> None:
            discover.run("schedule")
            if auto is not None:
                auto.after_run_soon()  # in its own thread: the schedule is never held

        def cancel() -> None:
            discover.request_stop()
            if auto is not None:
                auto.request_stop()

        def stop() -> None:
            scheduler.stop()
            if auto is not None:
                auto.stop()  # joined, bounded

        scheduler = WatcherScheduler(
            run, ready, times=config.schedule, timezone=config.timezone, cancel=cancel
        )
        if auto is not None:
            auto.restart()  # a schedule started anew considers its runs again
        scheduler.start(catch_up=discover.needs_catch_up())  # the catch-up runs in its thread
        discover.attach_schedule(scheduler.status)
        return stop


def local_endpoints(routing: ModelConfig) -> frozenset[str]:
    """The names of the ``providers.toml`` endpoints on this machine, whose markers are local."""
    return frozenset(
        name for name, endpoint in routing.endpoints.items() if is_local_host(endpoint.host)
    )


def exported_cv(
    exporter: FileExporter, snapshots: PackageSnapshotRepository
) -> Callable[[UUID, CvDocument], str | None]:
    """The host path of the ``.docx`` of an Offer's latest frozen version, or ``None``.

    The path checked on disk is the path answered. Before the first copy, the unversioned
    ``.docx`` an export wrote before story 3.10A is answered when it exists, named after
    ``document``'s header; ``None`` otherwise, or while the version's file is not on disk.
    """

    def found(offer_id: UUID, document: CvDocument) -> str | None:
        latest = snapshots.latest_for_offer(offer_id)
        if latest is None:
            return exporter.legacy_host_path(offer_id, document)
        version, frozen = latest.package_version, latest.cv_document
        if not exporter.exists(offer_id, version, frozen):
            return None
        return exporter.host_path(offer_id, version, frozen)

    return found


def _nothing() -> None:
    return None


def _ignore_url(offer: Offer, url: str) -> None:
    """No pasted URL's read is handed over."""


def wire_watcher(
    settings: Settings,
    sessions: StoreSessions,
    offers: StoreOffers,
    config: WatcherConfig,
    on_created: Callable[[Offer], None],
    employers: RegistryLike = EMPTY_REGISTRY,
) -> DiscoverStage:
    """Build the discover stage on the read-only IMAP mailbox and the LinkedIn digest parser.

    Its state lists the careers sources degraded now (story 8.5), of the employers still in
    ``employers``: an entry removed or renamed is no longer read, so never recovers.

    The address and the app password come from the settings; without them the stage records
    ``unconfigured`` runs and connects nowhere.
    """
    mailbox = ImapMailbox(
        folder=config.folder,
        senders=config.senders,
        user=settings.imap_user,
        password=settings.imap_password,
        connect=tls_connect(config.host, config.port),
    )
    return DiscoverStage(
        mailbox,
        LinkedInDigestParser(config.senders),
        offers,
        StoreWatcherRuns(sessions),
        first_run_days=config.first_run_days,
        on_created=on_created,
        timezone=ZoneInfo(config.timezone),
        careers_degraded=_live_degraded(StoreCareersHealth(sessions), employers),
    )


def _live_degraded(
    health: StoreCareersHealth, employers: RegistryLike
) -> Callable[[], list[DegradedSource]]:
    """The degraded careers sources of the registry's employers, both read on each call."""

    def degraded() -> list[DegradedSource]:
        names = tuple(entry.name for entry in registry_now(employers).employers)
        return in_registry(health.degraded_now(), names)

    return degraded


def _latest_version(snapshots: PackageSnapshotRepository, offer_id: UUID) -> int | None:
    """The Offer's latest frozen package version, or ``None`` before its first (story 9.6)."""
    latest = snapshots.latest_for_offer(offer_id)
    return None if latest is None else latest.package_version


def _no_stop() -> None:
    """Nothing to stop."""


def propulse_version() -> str:
    """ProPulse's installed version, for the careers fetcher's user agent."""
    try:
        return version(PACKAGE_NAME)
    except PackageNotFoundError:
        return UNKNOWN_VERSION


def wire_resolver(
    settings: Settings,
    sessions: StoreSessions,
    employers: EmployerRegistry,
    careers: CareersConfig,
    fetcher: CareersFetcher | None = None,
) -> ResolutionWorker:
    """Build the resolution worker on the careers fetcher over the employer registry (8.3b).

    The stage reads the top candidate's posting after a resolution finds candidates (8.4a).
    The registry is the file's merged with the entries accepted in the app, read when needed,
    and the idle worker runs the board probe (story 8.6a).

    It is not started. An empty registry makes a worker that never queues anything.

    Args:
        settings: The settings: the score threshold and the data directory.
        sessions: The store's one :class:`StoreSessions`.
        employers: The validated employer registry, from the file.
        careers: The careers fetcher's settings.
        fetcher: The careers fetcher; the HTTP one over the registry by default.
    """
    return _wire_careers(settings, sessions, employers, careers, fetcher).worker


def auto_settings(settings: Settings) -> AutoSettings:
    """Overnight generation's settings (story 9.4), validated when the settings were read."""
    return AutoSettings(
        enabled=settings.auto_generate,
        threshold=settings.auto_generate_threshold,
        max_per_run=settings.auto_generate_max_per_run,
        hosted_allowed=settings.auto_generate_hosted,
    )


def auto_hosted_role(
    settings: Settings, routing: ModelConfig, *, ensemble: bool
) -> Callable[[], str | None]:
    """The first generation role with a hosted route, read with each run (story 9.4).

    The keys are read from the environment on each call, so the run sees the routes of now.
    """

    def role() -> str | None:
        found = first_hosted_role(routing, hosted_keys(settings, routing), ensemble=ensemble)
        return None if found is None else found.value

    return role


def auto_budget(
    ledger: StoreCostLedger, pricing: Pricing | None
) -> Callable[[], tuple[int, int] | None]:
    """The month-to-date spend and the cap, read with each run; ``None`` without pricing."""

    def budget() -> tuple[int, int] | None:
        if pricing is None:
            return None
        return ledger.month_to_date(month_of(datetime.now(UTC))), pricing.cap_micro_eur

    return budget


@dataclass(frozen=True)
class _AutoReview:
    """The morning list's view of overnight generation: the tags, and the pause (story 9.4)."""

    reader: ReviewTags
    auto: AutoGeneration

    def tags(self, offers: Sequence[Offer]) -> Mapping[UUID, AutoReview]:
        return self.reader.tags(offers)

    def pause(self) -> AutoPause | None:
        return self.auto.pause()


class _AfterResolve:
    """What the worker calls on each Offer it resolved: a clear match confirms itself (9.3).

    The found postings' service is built after the worker it needs, so it is bound here once,
    by :func:`build_services`; until then, and without it, nothing is confirmed.
    """

    def __init__(self) -> None:
        self._confirm: Callable[[Offer], object] | None = None

    def bind(self, confirm: Callable[[Offer], object]) -> None:
        """Bind the service's ``auto_confirm``, once."""
        self._confirm = confirm

    def resolving(self, resolve: Resolver) -> Resolver:
        """``resolve``, followed by the bound confirmation of the same Offer."""

        def run(offer: Offer) -> ResolutionAttempt | None:
            attempt = resolve(offer)
            confirm = self._confirm
            if confirm is not None:
                confirm(offer)  # it never raises: a failure is emitted
            return attempt

        return run


@dataclass(frozen=True)
class _Careers:
    """The careers wiring: the live registry, the stage, its worker and the fetcher."""

    live: LiveRegistry
    store: StoreEmployerRegistry
    stage: ResolveStage
    worker: ResolutionWorker
    fetcher: CareersFetcher
    secret: StoreAuditSecret
    after: _AfterResolve = field(default_factory=_AfterResolve)
    """Binds the clear-match confirmation the worker runs after each Offer (story 9.3)."""
    decisions: threading.Lock = field(default_factory=threading.Lock)
    """The one lock every registry decision is taken under (stories 8.6a and 8.6b)."""


def probe_limits(careers: CareersConfig) -> ProbeLimits:
    """The board probe's caps from ``careers.toml`` (story 8.6a)."""
    return ProbeLimits(
        max_companies=careers.max_probe_companies_per_run,
        max_slugs=careers.max_slugs_per_company,
        requests_per_host=careers.probe_requests_per_host,
        offer_window=timedelta(days=careers.probe_offer_window_days),
        interval=timedelta(hours=careers.probe_interval_hours),
        max_seconds=float(careers.max_probe_seconds),
        denylist=Denylist(careers.probe_denylist, careers.probe_denylist_exact),
    )


def _wire_careers(
    settings: Settings,
    sessions: StoreSessions,
    employers: EmployerRegistry,
    careers: CareersConfig,
    fetcher: CareersFetcher | None,
) -> _Careers:
    """The live registry, the resolution stage, its worker, and the fetcher all read through.

    Every consumer reads the registry through the live one (story 8.6a): the file merged with
    the active accepted entries, from the store, at the moment it is needed.
    """
    store = StoreEmployerRegistry(sessions)
    secret = StoreAuditSecret(StoreSettings(sessions))
    live = LiveRegistry(employers, store, secret)
    if fetcher is None:
        fetcher = HttpCareersFetcher(
            live.current, careers, careers_cache_dir(settings.data_dir), version=propulse_version()
        )
    resolutions = StoreResolutions(sessions)
    stage = ResolveStage(
        live.current,
        fetcher,
        resolutions,
        index=index_employer,
        search=search_workday,
        postings=StorePostingReads(sessions),
        read=read_posting,
        decisions=StorePostingMatches(sessions),
        health=StoreCareersHealth(sessions),
    )
    offers = StoreOffers(sessions)
    prober = RegistryProber(
        live.current,
        offers,
        store,
        fetcher,
        probe_board,
        probe_limits(careers),
        threshold=settings.score_threshold,
        scores=StoreScores(sessions),
        application=StoreApplications(sessions).for_offer,
        secret=secret,
        name=board_name,
    )
    after = _AfterResolve()
    worker = ResolutionWorker(
        after.resolving(stage.run),
        live.current,
        threshold=settings.score_threshold,
        offers=offers,
        resolutions=resolutions,
        probe=prober.run_if_due,
    )
    return _Careers(live, store, stage, worker, fetcher, secret, after)


def wire_url_reader(employers: RegistryLike, fetcher: CareersFetcher) -> PostingUrlReader:
    """Build the reader of a pasted apply URL on the careers fetcher (story 8.4c).

    Args:
        employers: The employer registry, or what reads it now: its hosts and board entries.
        fetcher: The careers fetcher the resolution worker reads through too.
    """
    return PostingUrlReader(employers, fetcher, read_posting)


def wire_posting_matches(
    sessions: StoreSessions,
    employers: RegistryLike,
    fetcher: CareersFetcher,
    stage: ResolveStage,
    get: Callable[[UUID | int], Offer],
    on_hydrated: Callable[[Offer], None],
    *,
    rule: ClearMatchRule | None = None,
) -> PostingMatches:
    """Build the found postings' service over the store (story 8.4b).

    Args:
        sessions: The store's one :class:`StoreSessions`.
        employers: The employer registry, or what reads it now.
        fetcher: The careers fetcher a rejection reads the next candidates through.
        stage: The resolution stage, whose ``read_rank`` reads one candidate.
        get: The Offer with an id or a number.
        on_hydrated: Hands a confirmed Offer over to be scored again.
        rule: The clear-match thresholds (story 9.3, ``careers.toml``); ``None`` when off.
    """
    return PostingMatches(
        get,
        StoreOffers(sessions),
        StoreResolutions(sessions),
        StorePostingReads(sessions),
        StorePostingMatches(sessions),
        registry=employers,
        fetcher=fetcher,
        read_rank=stage.read_rank,
        on_hydrated=on_hydrated,
        rule=rule,
        application=StoreApplications(sessions).for_offer,
        hydrations=StoreMatchHydrations(sessions),
    )


def wire_registry_proposals(
    sessions: StoreSessions,
    wired: _Careers,
    manual: ManualOfferService,
    reader: PostingUrlReader,
) -> RegistryProposals:
    """Build the registry proposals' service (story 8.6a).

    An acceptance runs the resolution sweep at once; one from an Offer's Brief reads that
    offer's matched posting with the new entry's reader and stores it as ``driven``.
    """

    def confirm(offer_id: UUID, entry: Employer, url: str) -> OfferHydration:
        read = reader.read_entry(offer_id, entry, url)
        return manual.hydrate_read(offer_id, read, read.apply_url or url)

    return RegistryProposals(
        wired.store,
        wired.live.merged,
        wired.live.strict,
        manual.list,
        manual.get,
        decisions=StorePostingMatches(sessions),
        secret=wired.secret,
        invalidate=wired.live.invalidate,
        requeue=wired.worker.enqueue_due,
        confirm=confirm,
        lock=wired.decisions,
    )


def wire_url_proposals(
    sessions: StoreSessions,
    wired: _Careers,
    reader: PostingUrlReader,
    get: Callable[[UUID | int], Offer],
    hydrate: Callable[[UUID, PostingRead, str], OfferHydration],
) -> UrlProposals:
    """Build a pasted apply URL's proposals (story 8.6b).

    An acceptance runs the resolution sweep at once, then reads the pasted posting with the new
    entry's reader, its host's ``robots.txt`` sitemaps recorded first in the same run.
    """

    def read(offer_id: UUID, entry: Employer, url: str, before: RunHook) -> PostingRead:
        return reader.read_entry(offer_id, entry, url, before=before)

    return UrlProposals(
        wired.store,
        wired.live.merged,
        wired.live.strict,
        get,
        secret=wired.secret,
        health=StoreCareersHealth(sessions),
        read=read,
        hydrate=hydrate,
        observe=reader.observe,
        invalidate=wired.live.invalidate,
        requeue=wired.worker.enqueue_due,
        lock=wired.decisions,
    )


def _url_read(reader: PostingUrlReader, urls: UrlProposals) -> Callable[[UUID, str], PostingRead]:
    """A pasted URL's read, recording a ``generic`` entry's sitemaps on its host's contact."""

    def read(offer_id: UUID, url: str) -> PostingRead:
        return reader.read(offer_id, url, before=urls.observer_for(url))

    return read


def wire_ensemble(
    adapter: AdaptStage,
    gateway: LLMGateway,
    routing: ModelConfig,
    budgets: Mapping[LlmRole, float],
    extractor_budget_s: float,
    runs: EnsembleRunRepository | None = None,
) -> Ensemble:
    """The Ensemble, its ``CandidateSource`` port bound to the adaptation stage (stories 4.1-4.3).

    The stage's ``inputs_of``, ``generate_candidate`` and ``gate`` are the port: each candidate
    is gated by the same AD-11 gate as the baseline adaptation. One difference is the Ensemble's
    own: a tone violation discards a candidate there (AD-26, amended 2026-10-03), while the
    baseline only flags it. The extractor call runs within ``extractor_budget_s``, which the
    Ensemble passes to ``gate``. The Judge's call goes through ``gateway``, the same one the
    stage calls, so it is metered, capped, audited and traced alike.

    Args:
        adapter: The adaptation stage, whose seams the Ensemble's nodes call.
        gateway: The LLM gateway the Judge's call goes through.
        routing: The validated model routing, for the adapter roles' and ``JUDGE``'s chain
            versions.
        budgets: Each adapter role's call budget, and the ``JUDGE`` call budget, in seconds.
        extractor_budget_s: The ``CLAIM_EXTRACTOR`` call budget, in seconds: with the node
            margin, each gate node's timeout.
        runs: Where each run is stored; without it nothing is.

    Returns:
        The Ensemble; nothing from LangGraph is imported until its first run.
    """
    roles = (*ADAPTER_ROLES.values(), LlmRole.JUDGE)
    chains = {role: chain_version(routing, role) for role in roles}
    every = {**budgets, LlmRole.CLAIM_EXTRACTOR: extractor_budget_s}
    return Ensemble(adapter, gateway=gateway, budgets=every, chain_versions=chains, runs=runs)


@dataclass(frozen=True)
class EnsembleAdoption:
    """What adopting an Ensemble winner writes to (story 4.3b), when generation runs it.

    Attributes:
        adaptations: The adaptations, where a winner is stored.
        fallbacks: Where a kept adaptation's reason is recorded.
        ledger: The cost ledger, for the row linking a winner to its own call.
    """

    adaptations: AdaptationRepository
    fallbacks: EnsembleFallbackRepository
    ledger: CostLedger


def _ensemble_service(
    sessions: StoreSessions,
    find: Callable[[UUID | int], Offer],
    adapter: AdaptStage,
    gateway: LLMGateway,
    routing: ModelConfig,
    budgets: Mapping[LlmRole, float],
    extractor_budget_s: float,
    *,
    projector: CostProjector | None = None,
    adoption: EnsembleAdoption | None = None,
) -> tuple[EnsembleService, Ensemble, EnsembleAdapt | None]:
    """The Ensemble's service, the Ensemble itself, and generation's adapt step around it.

    The service stores each run and reads the latest back (story 4.3); it estimates a run's
    cost with ``projector`` and re-runs the Ensemble alone (story 4.6). With ``adoption``
    (``PROPULSE_ENSEMBLE`` on), generation's adapt step is :class:`EnsembleAdapt` (story 4.3b),
    whose Ensemble runs through the service's one-run-per-Offer guard, so a run started from
    the CLI or the overlay and one started by generation never overlap on the same Offer, and
    a re-run's winner is adopted through the same step. The Ensemble's prompt versions are what
    an adopted winner records.
    """
    runs = StoreEnsembleRuns(sessions)
    ensemble = wire_ensemble(adapter, gateway, routing, budgets, extractor_budget_s, runs)

    def run_ensemble(offer: Offer) -> EnsembleRecord:
        _, stored = service.run(offer.id)
        return stored

    adapt = (
        None if adoption is None else wire_ensemble_adapt(adapter, ensemble, run_ensemble, adoption)
    )
    service = EnsembleService(
        find,
        ensemble.record,
        runs.latest_for_offer,
        plan=ensemble.planned_calls,
        projector=projector,
        adopt=None if adapt is None else adapt.adopt,
    )
    return service, ensemble, adapt


def wire_overrides(
    sessions: StoreSessions,
    find: Callable[[UUID | int], Offer],
    adapter: AdaptStage,
    ensemble: Ensemble,
    applications: StoreApplications,
    adaptations: AdaptationRepository,
    ledger: CostLedger,
) -> EnsembleOverrides:
    """Bruno's choices over the Judge's pick (story 4.5), adopted under AdaptStage's cache key.

    The latest run is read from the same append-only ``ensemble_runs``; the chosen candidate's
    prompt version is the Ensemble's, as for an adopted winner (story 4.3b).
    """

    def prompt_versions() -> dict[EnsembleAdapter, str]:
        return ensemble.prompt_versions

    return EnsembleOverrides(
        find,
        StoreEnsembleRuns(sessions).latest_for_offer,
        StoreEnsembleOverrides(sessions),
        applications,
        adaptations,
        ledger,
        inputs_of=adapter.inputs_of,
        adapt_config=adapter.config_version,
        prompt_versions=prompt_versions,
    )


UNWIRED_EVENT: Final = "ensemble.unwired"
UNWIRED_REASON: Final = "no Ensemble call budgets were loaded from config/models.toml"


def ensemble_on(settings: Settings, budgets: Mapping[LlmRole, float] | None) -> bool:
    """Whether generation runs the Ensemble: ``PROPULSE_ENSEMBLE`` set, and its budgets loaded.

    A set switch without budgets is audited as ``ensemble.unwired``, a warning naming why
    (asked once per boot), and generation keeps the baseline alone.
    """
    if not settings.ensemble:
        return False
    if budgets is None:
        observability.emit(
            UNWIRED_EVENT,
            component=Component.ENSEMBLE,
            level="warning",
            status="unwired",
            payload={"reason": UNWIRED_REASON},
        )
        return False
    return True


def wire_ensemble_adapt(
    adapter: AdaptStage,
    ensemble: Ensemble,
    run_ensemble: Callable[[Offer], EnsembleRecord],
    adoption: EnsembleAdoption,
) -> EnsembleAdapt:
    """Generation's ``adapt`` step with the Ensemble after the baseline (story 4.3b).

    Without it (``PROPULSE_ENSEMBLE`` off, the default), the step is ``AdaptStage.run`` itself:
    generation is unchanged.

    Args:
        adapter: The adaptation stage.
        ensemble: The Ensemble, for its prompt versions.
        run_ensemble: Runs the Ensemble on an Offer through the service's guard.
        adoption: Where a winner is stored and a fallback recorded.
    """

    def input_hash(offer: Offer) -> str:
        return adapter.inputs_of(offer).input_hash()

    def prompt_versions() -> dict[EnsembleAdapter, str]:
        return ensemble.prompt_versions

    return EnsembleAdapt(
        adapter.run,
        run_ensemble,
        adaptations=adoption.adaptations,
        fallbacks=adoption.fallbacks,
        ledger=adoption.ledger,
        input_hash=input_hash,
        adapt_config=adapter.config_version,
        prompt_versions=prompt_versions,
    )


def wire_form_driving(settings: Settings) -> FormDriving:
    """The audited form driving service over the companion's loopback client (story 6.1)."""
    return FormDriving(CompanionFormDriver(settings.companion_url, settings.companion_token))


def wire_services(
    settings: Settings,
    sessions: StoreSessions,
    gateway: LLMGateway,
    routing: ModelConfig,
    *,
    cv_budget_s: float,
    score_budget_s: float,
    adapt_budget_s: float,
    extract_budget_s: float,
    answer_budget_s: float,
    watcher: WatcherConfig | None = None,
    pricing: Pricing | None = None,
    refusals: RefusalRecord | None = None,
    employers: EmployerRegistry = EMPTY_REGISTRY,
    careers: CareersConfig | None = None,
    careers_fetcher: CareersFetcher | None = None,
    ensemble_budgets: Mapping[LlmRole, float] | None = None,
) -> Services:
    """Build the serving services on the open store.

    Args:
        settings: The settings: the inbox, the score threshold, and the data directories.
        sessions: The store's one :class:`StoreSessions`.
        gateway: The LLM gateway.
        routing: The validated model routing, for the ``SCORER``, ``CV_ADAPTER``,
            ``CLAIM_EXTRACTOR`` and ``ANSWER_DRAFTER`` chains' versions.
        cv_budget_s: The budget of one CV import call, in seconds.
        score_budget_s: The budget of one Scorer call, in seconds.
        adapt_budget_s: The budget of one CV adaptation call, in seconds.
        extract_budget_s: The budget of one claim extraction call, in seconds.
        answer_budget_s: The budget of one answer drafting call, in seconds.
        watcher: The Watcher's settings; without them the app has no Watcher.
        pricing: The loaded pricing, for the cost meter's cap.
        refusals: The gateway meter's refusal record; without it or ``pricing`` the app has
            no cost meter.
        employers: The validated employer registry; empty by default.
        careers: The careers fetcher's settings; without them the app has no resolution
            worker and the Scorer hands nothing over.
        careers_fetcher: The careers fetcher; the HTTP one over ``employers`` by default.
        ensemble_budgets: Each Ensemble adapter role's call budget and the ``JUDGE`` call
            budget, in seconds: with the margin, each node's timeout; without them the app has
            no Ensemble routes.

    Returns:
        The services; no worker nor the Watcher's schedule is started.
    """
    inputs = StoreInputs(sessions)
    inbox = Inbox(settings)
    offers, scores, criteria = StoreOffers(sessions), StoreScores(sessions), StoreCriteria(sessions)
    ledger, adaptations = StoreCostLedger(sessions), StoreAdaptations(sessions)
    rejections = StoreRejections(sessions)
    stage = ScoreStage(
        gateway,
        criteria=criteria,
        inputs=inputs,
        scores=scores,
        ledger=ledger,
        call_budget_s=score_budget_s,
        chain_version=chain_version(routing, LlmRole.SCORER),
    )
    wired = (
        None
        if careers is None
        else _wire_careers(settings, sessions, employers, careers, careers_fetcher)
    )
    resolver = None if wired is None else wired.worker
    url_reader = None if wired is None else wire_url_reader(wired.live.current, wired.fetcher)
    worker = ScoringWorker(
        stage.run,
        offers,
        scores,
        on_scored=None if resolver is None else resolver.enqueue_if_eligible,
    )
    cv = CvInputsService(
        CvImportStage(gateway, extract_text, call_budget_s=cv_budget_s),
        inputs,
        inbox.locate,
        inbox.discard,
        inbox.digest,
        on_confirmed=worker.enqueue_stale,
    )
    scoring = OfferScoring(
        offers,
        scores,
        criteria,
        stage.run,
        threshold=settings.score_threshold,
        on_criteria=worker.enqueue_stale,
        parked=worker.parked,
        on_scored=None if resolver is None else resolver.enqueue_if_eligible,
    )
    enabled = ensemble_on(settings, ensemble_budgets)  # read once: one warning per boot
    adapter = AdaptStage(
        gateway,
        inputs=inputs,
        scores=scores,
        adaptations=adaptations,
        rejections=rejections,
        ledger=ledger,
        call_budget_s=adapt_budget_s,
        chain_version=chain_version(routing, LlmRole.CV_ADAPTER),
        extractor_budget_s=extract_budget_s,
        extractor_chain_version=chain_version(routing, LlmRole.CLAIM_EXTRACTOR),
        page_url=page_url,
        reuse_adopted=enabled,
    )
    url_proposals = (
        None
        if wired is None or url_reader is None
        else wire_url_proposals(
            sessions,
            wired,
            url_reader,
            lambda ref: manual.get(ref),
            lambda offer_id, read, url: manual.hydrate_read(offer_id, read, url),
        )
    )
    manual = ManualOfferService(
        offers,
        on_created=worker.enqueue,
        on_hydrated=worker.enqueue,
        read_url=(
            None
            if url_reader is None or url_proposals is None
            else _url_read(url_reader, url_proposals)
        ),
        on_url_read=_ignore_url if url_proposals is None else url_proposals.propose_board,
    )
    posting_matches = (
        None
        if wired is None or careers is None
        else wire_posting_matches(
            sessions,
            wired.live.current,
            wired.fetcher,
            wired.stage,
            manual.get,
            worker.enqueue,
            rule=careers.clear_match_rule,
        )
    )
    if wired is not None and posting_matches is not None:
        wired.after.bind(posting_matches.auto_confirm)
    registry_proposals = (
        None
        if wired is None or url_reader is None
        else wire_registry_proposals(sessions, wired, manual, url_reader)
    )
    exporter = FileExporter(settings, render_docx, render_pdf)
    drafts = StoreAnswerDrafts(sessions)
    applications = StoreApplications(sessions)
    observed = StoreObservedForms(sessions)
    field_lists = FieldLists(observed)
    answers = AnswerBook(
        manual.get,
        applications,
        drafts,
        StoreAnswerEdits(sessions),
        scores,
        field_lists=field_lists,
    )
    snapshots = StorePackageSnapshots(sessions)
    transitions = StoreApplicationTransitions(sessions)
    jobs = StoreJobs(sessions)
    drafter = AnswersStage(
        gateway,
        drafts=drafts,
        adaptations=adaptations,
        inputs=inputs,
        criteria=criteria,
        ledger=ledger,
        adapt_cache_key=adapter.cache_key,
        call_budget_s=answer_budget_s,
        chain_version=chain_version(routing, LlmRole.ANSWER_DRAFTER),
        extractor_budget_s=extract_budget_s,
        extractor_chain_version=chain_version(routing, LlmRole.CLAIM_EXTRACTOR),
        field_lists=field_lists,
    )
    package = OfferPackage(
        manual.get,
        adapter.run,
        adaptations,
        exporter,
        cache_key=adapter.cache_key,
        rejections=rejections,
        applications=applications,
        answers=answers.read,
        snapshots=snapshots,
        latest_job=jobs.latest_for_offer,
        answers_cache_key=drafter.cache_key,
        field_lists=field_lists,
    )
    fallbacks = StoreEnsembleFallbacks(sessions)
    ensemble = (
        None
        if ensemble_budgets is None
        else _ensemble_service(
            sessions,
            manual.get,
            adapter,
            gateway,
            routing,
            ensemble_budgets,
            extract_budget_s,
            projector=CostProjection(routing, pricing, ledger),
            adoption=EnsembleAdoption(adaptations, fallbacks, ledger) if enabled else None,
        )
    )
    overrides = (
        None
        if ensemble is None
        else wire_overrides(
            sessions, manual.get, adapter, ensemble[1], applications, adaptations, ledger
        )
    )
    ensemble_adapt = None if ensemble is None else ensemble[2]
    generation_adapt = adapter.run if ensemble_adapt is None else ensemble_adapt.run
    stages: dict[StageName, StageRun] = {
        "adapt": adapt_stage(generation_adapt),
        "answers": answers_stage(drafter.run),
    }
    runner = JobRunner(jobs, manual.get, stages, answers_only=answers_stage(drafter.run_answers))
    generator = GenerationWorker(runner, jobs)
    field_values = FieldListValues(inputs.current, exported_cv(exporter, snapshots))
    form_driving = wire_form_driving(settings)
    form_reader = FieldReading(form_driving, observed, field_lists)
    prefills = StorePrefills(sessions)
    prefill_states = PrefillStates(
        package.current,
        jobs.latest_for_offer,
        applications.for_offer,
        prefills,
        latest_draft=drafts.current,
        complete=lambda offer: not package.needs_drafting(offer),
    )
    sent_questions = SentQuestions(
        manual.get,
        applications.for_offer,
        prefills,
        prefills,
        CompanionStatusClient(settings.companion_url, settings.companion_token),
        latest_version=lambda offer_id: _latest_version(snapshots, offer_id),
    )
    generation = GenerationService(
        manual.get, adapter.cache_key, jobs, generator, answers_ready=drafter.cache_key
    )
    auto = AutoGeneration(
        offers.list,
        scores.current,
        applications.for_offer,
        jobs,
        generation,
        auto_settings(settings),
        hosted_role=auto_hosted_role(settings, routing, ensemble=enabled),
        budget=auto_budget(ledger, pricing),
        adapted=lambda offer: package.current(offer) is not None,
        first_scored_at=lambda offer: scores.first_scored_at(offer.id, text_hash(offer)),
        pending=(worker.pending,) if resolver is None else (worker.pending, resolver.pending),
    )
    tags = ReviewTags(
        jobs, applications.for_offer, snapshots.latest_for_offer, package.review_state
    )
    flow = PrefillFlow(
        manual.get,
        form_reader,
        Prefill(
            manual.get,
            package.package,
            field_lists,
            observed,
            form_driving,
            prefills,
            application=applications.for_offer,
            file_hashes=lambda snapshot: exporter.file_hashes(
                snapshot.offer_id, snapshot.package_version, snapshot.cv_document
            ),
        ),
        field_lists,
        prefill_states.state,
        needs_drafting=package.needs_drafting,
        start_answers=lambda offer: generation.start(offer.id, scope=ANSWERS_ONLY),
    )
    return Services(
        cv=cv,
        offers=manual,
        scoring=scoring,
        worker=worker,
        cv_version=inputs.current_version,
        package=package,
        generation=generation,
        generator=generator,
        field_values=field_values,
        answers=answers,
        brief=BriefReader(
            manual.get,
            scores,
            package.current,
            answers.read,
            jobs.latest_for_offer,
            ledger,
            fill=field_values.fill,
            page_url=page_url,
            latest_package=snapshots.latest_for_offer,
            application=applications.for_offer,
            submitted=transitions.submitted,
            local_endpoints=local_endpoints(routing),
            fallback=fallbacks.latest_for,
            field_lists=field_lists,
            prefill_state=prefill_states.state,
            answers_key=drafter.cache_key,
            sent_question=sent_questions.question,
        ),
        submission=Submission(manual.get, applications, transitions),
        settings=StoreSettings(sessions),
        discover=(
            None
            if watcher is None
            else wire_watcher(
                settings,
                sessions,
                offers,
                watcher,
                worker.enqueue,
                employers if wired is None else wired.live.current,
            )
        ),
        watcher=watcher,
        cost=(
            None
            if pricing is None or refusals is None
            else CostSource(ledger, pricing.cap_micro_eur, refusals)
        ),
        resolver=resolver,
        posting_matches=posting_matches,
        ensemble=None if ensemble is None else ensemble[0],
        ensemble_overrides=overrides,
        form_driving=form_driving,
        field_lists=field_lists,
        form_reader=LockedReading(flow),
        prefill=flow,
        prefill_states=prefill_states,
        sent_questions=sent_questions,
        registry_proposals=registry_proposals,
        url_proposals=url_proposals,
        hidden_offers=HiddenOfferService(StoreHiddenOffers(sessions), manual.get),
        auto=auto,
        auto_review=_AutoReview(tags, auto),
    )
