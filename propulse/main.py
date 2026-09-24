"""Composition root: the only module that constructs concrete adapters and injects them.

Adapters, the API and the Ensemble are wired here and nowhere else.

With no arguments, ``main`` serves. Boot runs in a fixed order:

1. the settings; without a well-formed ``PROPULSE_DB_KEY`` the app starts in error mode (below);
   then the model routing, ``config/models.toml``, and the pricing, ``config/pricing.toml``: an
   invalid file, or an anthropic model without pricing, exits 5 with one remedy line naming the
   role, key or model, before any store is opened;
2. the keyed engine on ``<data_dir>/propulse.db``;
3. schema migrations to ``head``, in-process (AD-22);
4. the audit sink is wired to the store, and ``store.migrated`` records the revision pair;
5. retention: ``audit_log`` rows older than 90 days move into one ``audit_archive`` row, and
   ``store.audit_compacted`` records how many, when there were any;
6. the first-run gate: keychain, CV location, then local inference, a failure blocking the
   checks after it; ``app.gate_evaluated`` records the three outcomes. Local inference probes
   every local server ``models.toml`` routes to (Ollama at ``OLLAMA_BASE_URL``, then LM Studio
   at ``LMSTUDIO_BASE_URL``) and passes only when each one answers; the remedy names every
   server that did not;
7. the LLM gateway is built on the cost ledger (story 2.2) and injected into the CV import
   service (story 1.8), then the API server, through the injected ``serve``, until SIGTERM or
   SIGINT;
8. on the way out the gateway is closed, the sink is unwired, then the engine is disposed.

Error mode: a missing or malformed key, or one the database rejects, no longer exits. One
stderr line names the remedy, and the app serves the gate page with keychain ``fail`` and the
other checks ``blocked``, without opening or creating any store. A store that cannot be used
still exits 3.

``audit [--component NAME] [--since DATE] [--until DATE] [--offer UUID] [--json]`` is the
read-only query command, run inside the container where the key already is. It reads through
a ``query_only`` engine; it never migrates, compacts or configures the emitter, and emits
nothing. Bad arguments are argparse's usage error (exit 2) and open no store.

``gate`` prints the three checks, one line each with the value it resolved, and exits 0 when
all are green, 1 otherwise; the keychain line also reports a store that is missing, behind or
ahead of this app. It opens the store read-only and emits nothing. It reads ``models.toml`` to
know which local servers to probe; an invalid routing exits 5 before anything else.

The CV location check passes when the CV file exists, or when a CV version was imported. With
``PROPULSE_CV_SOURCE`` unset, the CV is ``inbox/cv.docx`` or ``inbox/cv.pdf`` in the data
directory, the DOCX winning when both exist; voice samples are the ``.txt``, ``.docx`` and
``.pdf`` files of the ``voice`` folder beside it.

``cost [--month YYYY-MM]`` prints the month's model spend (the current UTC month by default),
the cap from ``pricing.toml`` and the percentage, then one line per role and provider
(``cloud``, ``local``, or ``cache`` for stage-cache hits). Like ``audit``, it
reads through a ``query_only`` engine and emits nothing.

``cv import [--yes]``, ``cv claims`` and ``cv require|unrequire FINGERPRINT`` are clients of
the serving app's CV endpoints on ``http://127.0.0.1:8000`` (AD-13): they never open the store.
``cv import`` prints the summary, then asks before saving; ``--yes`` skips the question.

``offer add --url U --title T --company C [--location L]`` (text on stdin), ``offer show
N|UUID`` and ``offer list`` are clients of the Offer endpoints in the same way (story 2.10).

A server that cannot start (the port is taken) exits 4 with a remedy; an invalid model routing
exits 5.

Each failure writes one stderr line naming a remedy, never the key and never a host path.
"""

import argparse
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from fastapi import FastAPI
from pydantic import ValidationError

from propulse import observability
from propulse.adapters.llm import build_gateway
from propulse.adapters.llm.probe import LMSTUDIO_PROBE_PATHS, OLLAMA_PROBE_PATHS, probe_inference
from propulse.adapters.render.extract import extract_text
from propulse.adapters.render.inbox import Inbox, cv_candidates, resolve_cv_source
from propulse.adapters.store import (
    StoreAuditQuery,
    StoreAuditSink,
    StoreCostLedger,
    StoreInputs,
    StoreOffers,
    StoreSessions,
    build_engine,
    compact_audit_log,
    run_migrations,
    schema_state,
)
from propulse.api import server
from propulse.api.app import create_app
from propulse.api.audit_cli import (  # noqa: F401 - parse_moment and OUT_OF_RANGE re-exported
    AUDIT_COMMAND,
    OUT_OF_RANGE,
    add_audit_parser,
    parse_moment,
)
from propulse.api.cost_cli import COST_COMMAND, add_cost_parser, run_cost
from propulse.api.cv import CvService
from propulse.api.cv_cli import CV_COMMAND, CvClientFactory, add_cv_parser, run_cv
from propulse.api.cv_client import CvClient
from propulse.api.offer_cli import OFFER_COMMAND, OfferClientFactory, add_offer_parser, run_offer
from propulse.api.offer_client import OfferClient
from propulse.api.offers import OfferService
from propulse.api.server import ServerStartError
from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    ImportBudgetError,
    ModelConfig,
    ModelConfigError,
    cv_import_budget,
    load_model_config,
)
from propulse.config.pricing import DEFAULT_PRICING_PATH, load_pricing
from propulse.config.settings import (
    DB_FILE_NAME,
    LMSTUDIO_BASE_URL_VAR,
    OLLAMA_BASE_URL_VAR,
    Settings,
)
from propulse.domain.components import Component
from propulse.domain.cost import MonthSpend, month_of
from propulse.domain.llm import Provider
from propulse.domain.preconditions import (
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    evaluate,
)
from propulse.observability import AuditCriteria
from propulse.observability.query import SINCE_BEFORE_UNTIL
from propulse.pipeline.cv_import import CvImportStage
from propulse.pipeline.cv_inputs import CvInputsService
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.ports.errors import StoreError, StoreKeyRejected

REMEDY: Final = (
    "PROPULSE_DB_KEY is not set: start ProPulse with `uv run python -m companion start`, "
    "not `docker compose up`"
)
KEY_REJECTED_REMEDY: Final = (
    "the database key does not open propulse.db: restore the original propulse/db-key keychain "
    "item; ProPulse will not replace it"
)
DATA_DIR_REMEDY: Final = (
    "the data directory /data is not usable: start ProPulse with `uv run python -m companion start`"
)
MALFORMED_KEY_REMEDY: Final = (
    "PROPULSE_DB_KEY is not a 64-character hexadecimal key: do not set it by hand; start "
    "ProPulse with `uv run python -m companion start`, which passes the keychain's key"
)
SETTINGS_REMEDY: Final = (
    "the ProPulse settings are not valid: check the PROPULSE_, OLLAMA_BASE_URL and "
    "LMSTUDIO_BASE_URL variables in the environment the companion or Docker Compose passes to "
    "the container"
)
NOT_MIGRATED_REMEDY: Final = (
    "the store has not been migrated with this key: restart ProPulse with "
    "`uv run python -m companion start`"
)
NO_STORE_REMEDY: Final = (
    "the store has not been created yet: start ProPulse with `uv run python -m companion start`"
)
STORE_NEWER_REMEDY: Final = "the store is newer than this app: update ProPulse"
PORT_REMEDY: Final = (
    f"port {server.PORT} is not available inside the container: stop whatever else listens "
    "on it, then start ProPulse again with `uv run python -m companion start`"
)
CONTAINER_PATH_LABEL: Final = " (a path inside the container)"
_RESTART: Final = "then start ProPulse again with `uv run python -m companion start`"
# Keyed by the companion's PROPULSE_KEYCHAIN_STATUS codes; a test keeps the two in sync.
KEYCHAIN_STATUS_REMEDIES: Final = {
    "unavailable": (
        "the companion could not read the database key from the OS keychain: make sure Windows "
        f"Credential Manager or the macOS login keychain is available and unlocked, {_RESTART}"
    ),
    "unsafe_backend": (
        "the companion's keyring backend is not an OS keychain that can hold the database key: "
        f"remove any PYTHON_KEYRING_BACKEND or keyringrc.cfg override, {_RESTART}"
    ),
    "key_missing_for_existing_db": (
        "the keychain has no propulse/db-key item, but a database exists: restore the original "
        "propulse/db-key keychain item; ProPulse will not create a new key over an existing "
        "database"
    ),
}
KEYCHAIN_RESOLVED: Final = "PROPULSE_DB_KEY, from the propulse/db-key keychain item"
EXIT_OK: Final = 0
EXIT_NO_KEY: Final = 1
EXIT_KEY_REJECTED: Final = 2
EXIT_STORE_UNUSABLE: Final = 3
EXIT_OUTPUT_FAILED: Final = 1
EXIT_SETTINGS_INVALID: Final = 1
EXIT_NOT_GREEN: Final = 1
EXIT_SERVER_FAILED: Final = 4
EXIT_MODEL_CONFIG_INVALID: Final = 5
MIGRATED_EVENT: Final = "store.migrated"
COMPACTED_EVENT: Final = "store.audit_compacted"
GATE_EVENT: Final = "app.gate_evaluated"
GATE_COMMAND: Final = "gate"
SINCE_BEFORE_UNTIL_USAGE: Final = "--since must come before --until"
INVALID_CRITERIA: Final = "the audit filters are not valid"
COMPACTION_FAILED_EVENT: Final = "store.audit_compaction_failed"
_WINDOWS_PATH: Final = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")

type Serve = Callable[[FastAPI], None]
type Probe = Callable[[str, Sequence[str]], bool]
type Gate = Callable[[], GateReport]
type CvVersion = Callable[[], int | None]


def load_settings() -> Settings | None:
    """Read the settings; a malformed key is dropped, so the app can start in error mode.

    Returns:
        The settings, with ``db_key`` ``None`` when it was missing or malformed; ``None`` when
        another setting is not valid.
    """
    return _load_settings()[0]


def _load_settings() -> tuple[Settings | None, bool]:
    """Read the settings, and tell whether a key was given but malformed.

    The validation error is deliberately dropped: its text can echo the rejected value.

    Returns:
        The settings (``None`` when a setting other than the key is not valid), and ``True``
        when ``PROPULSE_DB_KEY`` was set but malformed.
    """
    try:
        return Settings(), False
    except ValidationError:
        pass
    try:  # only the key differs, so this passing means the key alone was rejected
        return Settings(db_key=None), True
    except ValidationError:
        return None, False


def _refuse(remedy: str, code: int) -> int:
    """Write one remedy line to stderr and return the exit code."""
    sys.stderr.write(f"{remedy}\n")
    sys.stderr.flush()
    return code


def keychain_remedy(status: str | None) -> str:
    """Name the remedy for a missing key, from the companion's ``PROPULSE_KEYCHAIN_STATUS``.

    Args:
        status: The companion's code, or ``None`` when it set none (a bare Compose).

    Returns:
        The matching remedy; the companion start command when the code is absent or unknown.
    """
    return KEYCHAIN_STATUS_REMEDIES.get(status or "", REMEDY)


def _key_remedy(settings: Settings, malformed: bool) -> str:
    """The remedy for a key that is absent (by companion status) or malformed."""
    return MALFORMED_KEY_REMEDY if malformed else keychain_remedy(settings.keychain_status)


def _keychain(remedy: str | None) -> CheckResult:
    """The keychain result: ``pass`` when ``remedy`` is ``None``, otherwise ``fail``."""
    return CheckResult(
        precondition=Precondition.KEYCHAIN,
        outcome=CheckOutcome.PASS if remedy is None else CheckOutcome.FAIL,
        resolved=KEYCHAIN_RESOLVED,
        remedy=remedy,
    )


def host_path(settings: Settings, path: Path) -> str:
    """Show ``path`` as Bruno sees it on the host, when it lies under the data directory.

    Args:
        settings: The settings, for the data directory and ``PROPULSE_HOST_DATA_DIR``.
        path: A path inside the container.

    Returns:
        The host path, joined with the host's own separator; ``path`` itself when it lies
        outside the data directory or the host data directory is unknown.
    """
    host = (settings.host_data_dir or "").strip()
    if not host or not path.is_relative_to(settings.data_dir):
        return path.as_posix()
    separator = "\\" if _WINDOWS_PATH.match(host) else "/"
    parts = path.relative_to(settings.data_dir).parts
    return separator.join([host.rstrip("/\\"), *parts])


def _on_host(settings: Settings, path: Path) -> bool:
    """Whether :func:`host_path` can show ``path`` as a host path."""
    return bool((settings.host_data_dir or "").strip()) and path.is_relative_to(settings.data_dir)


def _no_cv_version() -> int | None:
    return None


def _cv_location(settings: Settings, cv_version: CvVersion = _no_cv_version) -> CheckResult:
    """Pass when the CV file exists, or when a CV version was imported into the store."""
    path = resolve_cv_source(settings)
    resolved = host_path(settings, path)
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
    label = "" if _on_host(settings, path) else CONTAINER_PATH_LABEL
    alternative = "" if len(cv_candidates(settings)) == 1 else " (or cv.pdf beside it)"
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
        paths: The listing paths that prove it answers.
        advice: What to do when it does not answer, for the remedy.
    """

    url: Callable[[Settings], str]
    paths: tuple[str, ...]
    advice: str


LOCAL_SERVERS: Final[Mapping[Provider, LocalServer]] = {
    Provider.OLLAMA: LocalServer(
        lambda settings: settings.ollama_base_url,
        OLLAMA_PROBE_PATHS,
        f"start Ollama on the host, or set {OLLAMA_BASE_URL_VAR}",
    ),
    Provider.LMSTUDIO: LocalServer(
        lambda settings: settings.lmstudio_base_url,
        LMSTUDIO_PROBE_PATHS,
        f"start LM Studio's local server on the host, or set {LMSTUDIO_BASE_URL_VAR}, or set "
        'provider = "ollama" in models.toml to use Ollama instead',
    ),
}
NO_LOCAL_PROVIDER: Final = "no local model in models.toml"
URL_SEPARATOR: Final = ", "
REMEDY_SEPARATOR: Final = "; also "


def check_local_servers(servers: Mapping[Provider, LocalServer]) -> None:
    """Refuse a table that misses a local provider, so boot never meets a ``KeyError``.

    Raises:
        RuntimeError: A local :class:`Provider` has no entry; it names the provider.
    """
    missing = [p.value for p in Provider if p.is_local and p not in servers]
    if missing:
        raise RuntimeError(f"no local server entry for provider {', '.join(missing)}")


check_local_servers(LOCAL_SERVERS)


def _local_urls(settings: Settings, local: Sequence[Provider]) -> str:
    """Every local server's URL, in probing order; what an unexpected failure resolves to."""
    urls = [LOCAL_SERVERS[provider].url(settings) for provider in local]
    return URL_SEPARATOR.join(urls) or NO_LOCAL_PROVIDER


def _local_inference(settings: Settings, probe: Probe, local: Sequence[Provider]) -> CheckResult:
    """Pass when every local server ``models.toml`` routes to answers its probe.

    Every routed server is probed, in order; ``resolved`` lists every URL tried and the remedy
    names each server that did not answer.
    """
    tried: list[str] = []
    failures: list[str] = []
    for provider in local:
        server = LOCAL_SERVERS[provider]
        url = server.url(settings)
        tried.append(url)
        if not probe(url, server.paths):
            failures.append(f"{server.advice}; ProPulse tried {url}")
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


def build_gate(
    settings: Settings,
    keychain: CheckResult,
    probe: Probe,
    *,
    routing: ModelConfig,
    cv_version: CvVersion = _no_cv_version,
) -> Gate:
    """Build the gate: the keychain result settled at boot, then the checks that re-run.

    Args:
        settings: The settings.
        keychain: The keychain result.
        probe: Probes one local inference server on the given listing paths.
        routing: The validated model routing: which local servers to probe.
        cv_version: The latest imported CV version, or ``None``; none without a store.

    Returns:
        A callable that evaluates the three checks in order, afresh on every call.
    """
    local = routing.local_providers()
    checks = {
        Precondition.KEYCHAIN: lambda: keychain,
        Precondition.CV_LOCATION: _guarded(
            Precondition.CV_LOCATION, lambda: _cv_location(settings, cv_version)
        ),
        Precondition.LOCAL_INFERENCE: _guarded(
            Precondition.LOCAL_INFERENCE,
            lambda: _local_inference(settings, probe, local),
            resolved=_local_urls(settings, local),
        ),
    }
    return lambda: evaluate(checks)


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


def _emit_gate(report: GateReport) -> None:
    """Record the three outcomes; no path and no URL."""
    observability.emit(
        GATE_EVENT,
        component=Component.API,
        level="info" if report.green else "warning",
        payload={result.precondition.value: result.outcome.value for result in report.results},
    )


def _start_app(
    gate: Gate, serve: Serve, cv: CvService | None = None, offers: OfferService | None = None
) -> int:
    """Evaluate the gate once, record the outcomes, then serve until shutdown."""
    _emit_gate(gate())
    try:
        serve(create_app(gate, cv=cv, offers=offers))
    except ServerStartError:
        return _refuse(PORT_REMEDY, EXIT_SERVER_FAILED)
    return EXIT_OK


def _serve_error_mode(
    settings: Settings, remedy: str, serve: Serve, probe: Probe, routing: ModelConfig
) -> int:
    """Serve the gate page with keychain ``fail``, opening no store.

    Args:
        settings: The settings.
        remedy: The keychain remedy, also written once to stderr.
        serve: Runs the server until shutdown.
        probe: Probes the local inference server; never called, since the check is blocked.
        routing: The validated model routing.

    Returns:
        0 after a clean shutdown, 4 when the server could not start.
    """
    _refuse(remedy, EXIT_OK)
    return _start_app(build_gate(settings, _keychain(remedy), probe, routing=routing), serve)


def _serve(
    settings: Settings,
    serve: Serve,
    probe: Probe,
    *,
    malformed: bool = False,
    models_path: Path = DEFAULT_MODELS_PATH,
    pricing_path: Path = DEFAULT_PRICING_PATH,
) -> int:
    """Check the model routing and pricing, open, migrate and compact the store, then serve.

    The gateway is built once the store is ready, and closed on the way out.
    The engine is always disposed. Without a key, or with one the database rejects, the app
    serves in error mode instead.

    Args:
        settings: The settings.
        serve: Runs the server until shutdown; called only after the migrations and retention
            committed and the gate was evaluated.
        probe: Probes the local inference server.
        malformed: ``PROPULSE_DB_KEY`` was set but malformed.
        models_path: The model routing file; the shipped ``models.toml`` by default.
        pricing_path: The pricing file; the shipped ``pricing.toml`` by default.

    Returns:
        0 after a clean shutdown, 3 when the data directory or the store is not usable,
        retention included, 4 when the server could not start, 5 when the model routing or
        the pricing is not valid.
    """
    try:
        model_config = load_model_config(models_path)
        pricing = load_pricing(pricing_path)
        pricing.require_models(model_config)
    except ModelConfigError as err:  # PricingError included; it names a key or model only
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    try:
        cv_budget = cv_import_budget(model_config)
    except ImportBudgetError as err:  # it names the row only
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    if settings.db_key is None:
        return _serve_error_mode(
            settings, _key_remedy(settings, malformed), serve, probe, model_config
        )
    engine = build_engine(settings.data_dir / DB_FILE_NAME, settings.db_key.get_secret_value())
    try:
        try:
            from_revision, to_revision = run_migrations(engine)
        except StoreKeyRejected:
            key_rejected = True  # served below, once the engine is released; the file is untouched
        except StoreError:  # StoreUnavailable included
            return _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
        else:
            key_rejected = False
        if not key_rejected:
            sessions = StoreSessions(engine)  # the one instance: later wiring shares it too
            observability.configure(StoreAuditSink(sessions))
            observability.emit(
                MIGRATED_EVENT,
                component=Component.STORE,
                payload={"from_revision": from_revision, "to_revision": to_revision},
            )
            if not _compact(sessions):
                return _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
            gateway = build_gateway(
                settings, model_config, ledger=StoreCostLedger(sessions), pricing=pricing
            )
            try:
                inputs = StoreInputs(sessions)
                inbox = Inbox(settings)
                service = CvInputsService(
                    CvImportStage(gateway, extract_text, call_budget_s=cv_budget),
                    inputs,
                    inbox.locate,
                    inbox.discard,
                    inbox.digest,
                )
                gate = build_gate(
                    settings,
                    _keychain(None),
                    probe,
                    routing=model_config,
                    cv_version=inputs.current_version,
                )
                offers = ManualOfferService(StoreOffers(sessions))
                return _start_app(gate, serve, cv=service, offers=offers)
            finally:
                gateway.close()
    finally:
        observability.configure(None)
        engine.dispose()
    return _serve_error_mode(settings, KEY_REJECTED_REMEDY, serve, probe, model_config)


def _compact(sessions: StoreSessions) -> bool:
    """Run retention and record it.

    Returns:
        ``True`` once done, ``False`` after recording the failure; nothing was then archived
        or deleted.
    """
    try:
        compaction = compact_audit_log(sessions)
    except StoreError as err:
        observability.emit(
            COMPACTION_FAILED_EVENT,
            component=Component.STORE,
            level="error",
            payload=observability.describe_error(err),
        )
        return False
    if compaction.row_count > 0:
        observability.emit(
            COMPACTED_EVENT,
            component=Component.STORE,
            payload={"row_count": compaction.row_count, "archive_id": compaction.archive_id},
        )
    return True


_SCHEMA_REMEDIES: Final = {
    "at_head": None,
    "behind": NOT_MIGRATED_REMEDY,
    "ahead": STORE_NEWER_REMEDY,
}


def _gate_keychain(read_state: Callable[[], str] | None) -> CheckResult:
    """Settle the keychain check on the read-only engine, for the ``gate`` command.

    The store's own state is reported here too, since the key is only proven by opening it:
    not created yet (``read_state`` is ``None``), not migrated, newer than this app, or
    unreadable.
    """
    if read_state is None:
        return _keychain(NO_STORE_REMEDY)
    try:
        state = read_state()
    except StoreKeyRejected:
        return _keychain(KEY_REJECTED_REMEDY)
    except StoreError:  # StoreUnavailable included
        return _keychain(DATA_DIR_REMEDY)
    return _keychain(_SCHEMA_REMEDIES[state])


def _gate_status(
    settings: Settings,
    probe: Probe,
    *,
    malformed: bool = False,
    models_path: Path = DEFAULT_MODELS_PATH,
) -> int:
    """Print the three checks, one line each; emits nothing and writes nothing to the store.

    Args:
        settings: The settings.
        probe: Probes the local inference server.
        malformed: ``PROPULSE_DB_KEY`` was set but malformed.
        models_path: The model routing file, naming the local servers to probe.

    Returns:
        0 when all are green, 1 otherwise or when stdout failed, 5 when the model routing is
        not valid.
    """
    try:
        routing = load_model_config(models_path)
    except ModelConfigError as err:  # it names a role or key only
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    if settings.db_key is None:
        keychain = _keychain(_key_remedy(settings, malformed))
        report = build_gate(settings, keychain, probe, routing=routing)()
    else:
        db_path = settings.data_dir / DB_FILE_NAME
        engine = (
            build_engine(db_path, settings.db_key.get_secret_value(), read_only=True)
            if db_path.is_file()
            else None
        )
        try:
            keychain = _gate_keychain(None if engine is None else lambda: schema_state(engine))
            if engine is None or keychain.outcome is not CheckOutcome.PASS:
                report = build_gate(settings, keychain, probe, routing=routing)()
            else:  # the store is at head: the CV check may also pass on an imported version
                inputs = StoreInputs(StoreSessions(engine))
                gate = build_gate(
                    settings,
                    keychain,
                    probe,
                    routing=routing,
                    cv_version=inputs.current_version,
                )
                report = gate()
        finally:
            if engine is not None:
                engine.dispose()
    if not observability.write_gate_report(report):
        return EXIT_OUTPUT_FAILED
    return EXIT_OK if report.green else EXIT_NOT_GREEN


def _read_only[T](
    settings: Settings, read: Callable[[StoreSessions], T], *, malformed: bool = False
) -> tuple[T, None] | tuple[None, int]:
    """Run ``read`` on a read-only engine, disposed afterwards; nothing is migrated or emitted.

    A missing database file is refused before any connection, so the reader never creates one.

    Returns:
        What ``read`` returned, or the exit code after one stderr remedy line: 1 when the key
        is missing, 2 when it does not open the database, 3 when the data directory or the
        store is not usable.
    """
    if settings.db_key is None:
        return None, _refuse(_key_remedy(settings, malformed), EXIT_NO_KEY)
    db_path = settings.data_dir / DB_FILE_NAME
    if not db_path.is_file():
        return None, _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
    engine = build_engine(db_path, settings.db_key.get_secret_value(), read_only=True)
    try:
        return read(StoreSessions(engine)), None
    except StoreKeyRejected:
        return None, _refuse(KEY_REJECTED_REMEDY, EXIT_KEY_REJECTED)
    except StoreError:  # StoreUnavailable included
        return None, _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
    finally:
        engine.dispose()


def _query(
    settings: Settings, criteria: AuditCriteria, *, as_json: bool, malformed: bool = False
) -> int:
    """Read the matching audit entries on a read-only engine and write the report to stdout.

    Args:
        settings: The settings.
        criteria: The filters.
        as_json: Full JSON objects instead of human-readable lines.
        malformed: ``PROPULSE_DB_KEY`` was set but malformed.

    Returns:
        0 once the report is written, 1 when stdout failed, otherwise as :func:`_read_only`.
    """
    entries, refused = _read_only(
        settings, lambda sessions: StoreAuditQuery(sessions).find(criteria), malformed=malformed
    )
    if entries is None:
        return EXIT_STORE_UNUSABLE if refused is None else refused
    if not observability.write_report(entries, as_json=as_json):
        return EXIT_OUTPUT_FAILED
    return EXIT_OK


def _cost(
    settings: Settings,
    month: str | None,
    *,
    malformed: bool = False,
    pricing_path: Path = DEFAULT_PRICING_PATH,
) -> int:
    """Print a month's spend, the cap and the per-role breakdown, read on a read-only engine.

    Args:
        settings: The settings.
        month: The UTC month, ``YYYY-MM``; the current one when ``None``.
        malformed: ``PROPULSE_DB_KEY`` was set but malformed.
        pricing_path: The pricing file, for the cap; the shipped ``pricing.toml`` by default.

    Returns:
        0 once the report is written, 1 when stdout failed, 5 when the pricing is not valid,
        otherwise as :func:`_read_only`.
    """
    try:
        pricing = load_pricing(pricing_path)
    except ModelConfigError as err:
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    chosen = month or month_of(datetime.now(UTC))

    def read(sessions: StoreSessions) -> MonthSpend:
        roles = StoreCostLedger(sessions).breakdown(chosen)  # one read: the total is its sum
        return MonthSpend(
            month=chosen,
            spent_micro_eur=sum(role.cost_micro_eur for role in roles),
            cap_micro_eur=pricing.cap_micro_eur,
            roles=roles,
        )

    spend, refused = _read_only(settings, read, malformed=malformed)
    if spend is None:
        return EXIT_STORE_UNUSABLE if refused is None else refused
    return run_cost(spend)


def build_parser() -> argparse.ArgumentParser:
    """Build the command line: no command serves, ``audit`` queries, ``gate`` checks."""
    parser = argparse.ArgumentParser(
        prog="python -m propulse.main", description="ProPulse. Without a command, it serves."
    )
    commands = parser.add_subparsers(dest="command")
    add_audit_parser(commands)
    commands.add_parser(
        GATE_COMMAND,
        help="print the first-run checks and the values they resolved (read-only)",
        description="Print each first-run check; exit 0 when all pass, 1 otherwise.",
    )
    add_cost_parser(commands)
    add_cv_parser(commands)
    add_offer_parser(commands)
    return parser


def _criteria(parser: argparse.ArgumentParser, args: argparse.Namespace) -> AuditCriteria:
    """Build the criteria, or exit through argparse's usage error (exit 2)."""
    try:
        return AuditCriteria(
            component=args.component, since=args.since, until=args.until, offer_id=args.offer
        )
    except ValidationError as err:
        if any(SINCE_BEFORE_UNTIL in error["msg"] for error in err.errors(include_input=False)):
            parser.error(SINCE_BEFORE_UNTIL_USAGE)
        parser.error(INVALID_CRITERIA)


def main(
    serve: Serve = server.serve,
    *,
    argv: Sequence[str] | None = None,
    probe: Probe = probe_inference,
    models_path: Path = DEFAULT_MODELS_PATH,
    pricing_path: Path = DEFAULT_PRICING_PATH,
    cv_client: CvClientFactory = CvClient,
    offer_client: OfferClientFactory = OfferClient,
) -> int:
    """Serve, or run the ``audit``, ``gate``, ``cost``, ``cv`` or ``offer`` command.

    Arguments are parsed before anything else, so a usage error opens no store.

    Args:
        serve: Runs the API server until shutdown; uvicorn on ``0.0.0.0:8000`` by default.
        argv: The arguments after the program name; none, which serves, by default.
        probe: Probes one local inference server on the given listing paths; the ``httpx``
            probe by default.
        models_path: The model routing file; the shipped ``models.toml`` by default. The
            ``cv import`` read timeout is derived from its ``CV_IMPORTER`` row too.
        pricing_path: The pricing file; the shipped ``pricing.toml`` by default.
        cv_client: Builds the ``cv`` command's client of the running app.
        offer_client: Builds the ``offer`` command's client of the running app.

    Returns:
        0 after a clean shutdown, a written report, a green gate or a ``cv`` or ``offer``
        action done; 1 when the settings are not valid, the ``audit`` key is missing, a report
        could not be written, the gate is not green or a ``cv`` or ``offer`` action failed; 2
        when the ``audit`` key does not open the database or an ``offer`` input is invalid; 3
        when the data directory or the store is not usable; 4 when the server could not start;
        5 when the model routing or the pricing is not valid.

    Raises:
        SystemExit: The arguments are invalid (code 2), or ``--help`` was asked (code 0).
    """
    parser = build_parser()
    args = parser.parse_args([] if argv is None else list(argv))
    if args.command == CV_COMMAND:  # a client of the running app: no settings, no store
        return run_cv(args, cv_client, models_path=models_path)
    if args.command == OFFER_COMMAND:  # likewise: a client, reading the text from stdin
        return run_offer(args, offer_client)
    criteria = _criteria(parser, args) if args.command == AUDIT_COMMAND else None
    settings, malformed = _load_settings()
    if settings is None:
        return _refuse(SETTINGS_REMEDY, EXIT_SETTINGS_INVALID)
    if criteria is not None:
        return _query(settings, criteria, as_json=args.json, malformed=malformed)
    if args.command == GATE_COMMAND:
        return _gate_status(settings, probe, malformed=malformed, models_path=models_path)
    if args.command == COST_COMMAND:
        return _cost(settings, args.month, malformed=malformed, pricing_path=pricing_path)
    return _serve(
        settings,
        serve,
        probe,
        malformed=malformed,
        models_path=models_path,
        pricing_path=pricing_path,
    )


if __name__ == "__main__":
    raise SystemExit(main(argv=sys.argv[1:]))
