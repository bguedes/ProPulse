"""Composition root: the only module that constructs concrete adapters and injects them.

Adapters, the API and the Ensemble are wired here and nowhere else.

With no arguments, ``main`` serves. Boot runs in a fixed order:

1. the settings; without a well-formed ``PROPULSE_DB_KEY`` the app starts in error mode (below);
   then the hosted endpoints, ``config/providers.toml``, the model routing,
   ``config/models.toml``, and the pricing, ``config/pricing.toml``: an invalid file, or a
   hosted model without pricing, exits 5 with one remedy line naming the entry, role, key or
   model, before any store is opened; so does a role whose own row is hosted when its key did
   not reach the container, one line per role naming the ``companion key set`` command; an
   invalid ``config/watcher.toml`` or ``config/careers.toml``, or an invalid employer registry
   (``employers.toml``, absent meaning empty), exits 5 the same way;
2. the keyed engine on ``<data_dir>/propulse.db``;
3. schema migrations to ``head``, in-process (AD-22), once a database that is behind is copied to
   ``propulse.db.<revision>.bak`` (the three newest kept; a failed copy refuses to migrate);
4. the audit sink is wired to the store, and ``store.migrated`` records the revision pair;
5. retention: ``audit_log`` rows older than 90 days move into one ``audit_archive`` row, and
   ``store.audit_compacted`` records how many, when there were any; a failure is recorded
   as ``store.audit_compaction_failed`` and the app still serves, the next boot retrying; then
   stored digest chrome is swept once (:mod:`propulse.pipeline.digest_chrome`);
6. the first-run gate: keychain, local inference, then the CV location, a failure blocking the
   checks after it; ``app.gate_evaluated`` records the three outcomes. Local inference probes
   every local server ``models.toml`` routes to (Ollama at ``OLLAMA_BASE_URL``, then LM Studio
   at ``LMSTUDIO_BASE_URL``) and passes only when each one answers and lists every model its
   rows name; the remedy names every server that did not answer, and every model missing
   from a listing;
7. the LLM gateway is built on the cost ledger (story 2.2) and injected into the CV import
   service (story 1.8), the Scorer (story 2.4) and the CV adaptation (story 3.1), wired by
   ``propulse.composition``; the background Scorer starts, then the mailbox Watcher's schedule
   (story 2.3); each waits only for the checks it needs (retro A4: the Watcher for the
   keychain, a hosted Scorer for the keychain and the CV, a local one for the whole gate); the
   roles that leave the machine are printed on stdout; then the API server runs, through the
   injected ``serve``, until SIGTERM or SIGINT. Opt-in tracing (story 4.8) wraps the gateway
   the services receive, and its collector is listed; off, nothing of it is imported or built;
8. on the way out the Watcher's schedule, the Scorer, the gateway and tracing are stopped, the
   sink is unwired, then the engine is disposed.

Error mode: a missing or malformed key, or one the database rejects, no longer exits. One
stderr line names the remedy, and the app serves the gate page with keychain ``fail`` and the
other checks ``blocked``, without opening or creating any store. A store that cannot be used
still exits 3, as does a failed backup or migration, each with its own remedy.

``audit [--component NAME] [--since DATE] [--until DATE] [--offer UUID] [--json]`` is the
read-only query command, run inside the container where the key already is. It reads through
a ``query_only`` engine; it never migrates, compacts or configures the emitter, and emits
nothing. Bad arguments are argparse's usage error (exit 2) and open no store.

``gate`` prints the three checks, one line each with the value it resolved, and exits 0 when
all are green, 1 otherwise; the keychain line also reports a store that is missing, behind or
ahead of this app. The roles that leave the machine follow. It opens the store read-only and
emits nothing. It reads ``models.toml`` to know which local servers to probe; an invalid
routing, an invalid employer registry, or a hosted role without its key, exits 5 before
anything else.

The CV location check passes when the CV file exists, or when a CV version was imported. With
``PROPULSE_CV_SOURCE`` unset, the CV is ``inbox/cv.docx`` or ``inbox/cv.pdf`` in the data
directory, the DOCX winning when both exist; voice samples are the ``.txt``, ``.docx`` and
``.pdf`` files of the ``voice`` folder beside it.

``cost [--month YYYY-MM]`` prints the month's model spend (the current UTC month by default),
the cap from ``pricing.toml`` and the percentage, then one line per role and provider
(``anthropic``, ``ollama``, ``lmstudio``, an endpoint's name, or ``cache`` for stage-cache
hits), then a ``by provider`` section, one line per provider or endpoint, summing to the
month's spend. Like ``audit``, it reads through a ``query_only`` engine and emits nothing.

``cv import [--yes]``, ``cv claims`` and ``cv require|unrequire FINGERPRINT`` are clients of
the serving app's CV endpoints on ``http://127.0.0.1:8000`` (AD-13): they never open the store.
``cv import`` prints the summary, then asks before saving; ``--yes`` skips the question.

``offer add --url U --title T --company C [--location L]`` (text on stdin), ``offer show
N|UUID``, ``offer list [--all]``, ``offer score N|UUID [--force]``, ``offer adapt N|UUID
[--force]`` and ``offer ensemble N|UUID`` are clients of the Offer endpoints in the same way
(stories 2.10, 2.4, 3.1, 4.1); so are ``criteria show`` and ``criteria set`` (TOML on stdin),
and ``watch run`` and ``watch status`` (story 2.3).

A server that cannot start (the port is taken) exits 4 with a remedy; an invalid model routing
exits 5.

Each failure writes one stderr line naming a remedy, never the key and never a host path.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from fastapi import FastAPI
from pydantic import ValidationError

from propulse import observability
from propulse.adapters.llm import build_gateway
from propulse.adapters.llm.probe import probe_inference
from propulse.adapters.store import (
    StoreAuditQuery,
    StoreAuditSink,
    StoreCostLedger,
    StoreInputs,
    StoreSessions,
    backup_before_migration,
    build_engine,
    compact_audit_log,
    run_migrations,
    schema_state,
    store_write_refusal,
    sweep_digest_chrome,
    with_sqlite_code,
)
from propulse.adapters.tracing import Tracing
from propulse.adapters.tracing import configure as configure_tracing
from propulse.api import server
from propulse.api.app import GATE_EVENT, create_app, emit_gate  # noqa: F401 - re-exported
from propulse.api.audit_cli import (  # noqa: F401 - parse_moment and OUT_OF_RANGE re-exported
    AUDIT_COMMAND,
    OUT_OF_RANGE,
    add_audit_parser,
    parse_moment,
)
from propulse.api.cli import GATE_COMMAND, build_parser
from propulse.api.cost_cli import COST_COMMAND, run_cost
from propulse.api.criteria_cli import CRITERIA_COMMAND, run_criteria
from propulse.api.cv_cli import CV_COMMAND, CvClientFactory, run_cv
from propulse.api.cv_client import CvClient
from propulse.api.gate import ServeMode
from propulse.api.offer_cli import OFFER_COMMAND, OfferClientFactory, run_offer
from propulse.api.offer_client import OfferClient
from propulse.api.server import ServerStartError
from propulse.api.watch_cli import WATCH_COMMAND, WatchClientFactory, run_watch
from propulse.api.watch_client import WatchClient
from propulse.composition import (  # noqa: F401 - the gate names are re-exported
    KEYCHAIN_RESOLVED,
    LOCAL_SERVERS,
    NO_LOCAL_PROVIDER,
    Gate,
    Probe,
    Services,
    build_gate,
    check_local_servers,
    generator_ready,
    keychain_check,
    missing_key_lines,
    scorer_ready,
    shared_gate,
    stop_quietly,
    watcher_ready,
    wire_services,
)
from propulse.config.careers import DEFAULT_CAREERS_PATH, load_careers_config
from propulse.config.employers import load_employers
from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    CallBudgets,
    ImportBudgetError,
    ModelConfig,
    ModelConfigError,
    load_model_config,
)
from propulse.config.pricing import DEFAULT_PRICING_PATH, load_pricing
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, load_endpoints
from propulse.config.settings import DB_FILE_NAME, DB_KEY_ITEM, Settings
from propulse.config.watcher import DEFAULT_WATCHER_PATH, load_watcher_config
from propulse.domain.components import Component
from propulse.domain.cost import MonthSpend, month_of
from propulse.domain.preconditions import CheckOutcome, CheckResult
from propulse.observability import AuditCriteria
from propulse.observability.query import SINCE_BEFORE_UNTIL
from propulse.pipeline.digest_chrome import sweep_chrome_once
from propulse.ports.errors import (
    StoreBackupFailed,
    StoreError,
    StoreKeyRejected,
    StoreMigrationFailed,
)

REMEDY: Final = (
    "PROPULSE_DB_KEY is not set: start ProPulse with `uv run python -m companion start`, "
    "not `docker compose up`"
)
KEY_REJECTED_REMEDY: Final = (
    f"the database key does not open {DB_FILE_NAME}: restore the original {DB_KEY_ITEM} "
    f"keychain item, or, if {DB_FILE_NAME} is not a ProPulse database, move it aside; ProPulse "
    "will not replace the key"
)
DATA_DIR_REMEDY: Final = (
    "the data directory /data is not usable: start ProPulse with `uv run python -m companion start`"
)
_RESTART: Final = "then start ProPulse again with `uv run python -m companion start`"
MIGRATION_FAILED_REMEDY: Final = (
    f"the schema migration of {DB_FILE_NAME} failed and was undone: update ProPulse, {_RESTART}"
)
BACKUP_FAILED_REMEDY: Final = (
    f"{DB_FILE_NAME} could not be backed up before its schema migration, so none ran: free space "
    f"in the data directory and make sure you may write to it, {_RESTART}"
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
        f"the keychain has no {DB_KEY_ITEM} item, but a database exists: restore the original "
        f"{DB_KEY_ITEM} keychain item; ProPulse will not create a new key over an existing "
        "database"
    ),
}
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
SINCE_BEFORE_UNTIL_USAGE: Final = "--since must come before --until"
INVALID_CRITERIA: Final = "the audit filters are not valid"
COMPACTION_FAILED_EVENT: Final = "store.audit_compaction_failed"

type Serve = Callable[[FastAPI], None]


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


def _start_app(gate: Gate, serve: Serve, services: Services | None = None) -> int:
    """Evaluate the gate once, record the outcomes, list what leaves the machine, then serve."""
    report = gate()
    emit_gate(report)
    observability.write_hosted_routes(report.hosted, collector=report.trace_collector)
    try:
        app = create_app(gate, mode=ServeMode.ERROR) if services is None else services.app(gate)
        serve(app)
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
    return _start_app(build_gate(settings, keychain_check(remedy), probe, routing=routing), serve)


def _serve(
    settings: Settings,
    serve: Serve,
    probe: Probe,
    *,
    malformed: bool = False,
    models_path: Path = DEFAULT_MODELS_PATH,
    pricing_path: Path = DEFAULT_PRICING_PATH,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
    watcher_path: Path = DEFAULT_WATCHER_PATH,
    careers_path: Path = DEFAULT_CAREERS_PATH,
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
        providers_path: The hosted endpoints file; the shipped ``providers.toml`` by default.
        watcher_path: The Watcher's settings; the shipped ``watcher.toml`` by default.
        careers_path: The careers fetcher's settings; the shipped ``careers.toml`` by default.

    Returns:
        0 after a clean shutdown, 3 when the data directory or the store is not usable (a
        retention failure is not fatal), 4 when the server could not start, 5 when the model
        routing, the pricing, the Watcher's or the careers fetcher's settings are not valid,
        or a role's own hosted row has no key.
    """
    try:
        model_config = load_model_config(models_path, load_endpoints(providers_path))
        pricing = load_pricing(pricing_path)
        pricing.require_models(model_config)
        watcher = load_watcher_config(watcher_path)
        employers = load_employers(settings.employers_path)
        careers = load_careers_config(careers_path)
    except ModelConfigError as err:  # Pricing, Watcher, Employers and CareersConfigError too
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    try:
        budgets = CallBudgets.of(model_config)
    except ImportBudgetError as err:  # it names the row only
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    if settings.db_key is None:
        return _serve_error_mode(
            settings, _key_remedy(settings, malformed), serve, probe, model_config
        )
    missing = missing_key_lines(settings, model_config)  # names the role and endpoint only
    if missing:
        return _refuse("\n".join(missing), EXIT_MODEL_CONFIG_INVALID)
    db_path = settings.data_dir / DB_FILE_NAME
    if refusal := store_write_refusal(db_path, settings.host_data_dir):  # e.g. an older image's uid
        return _refuse(refusal, EXIT_STORE_UNUSABLE)
    engine = build_engine(db_path, settings.db_key.get_secret_value())
    tracing: Tracing | None = None
    try:
        try:
            backup_before_migration(engine, db_path)  # only when a migration is pending
            from_revision, to_revision = run_migrations(engine)
        except StoreKeyRejected:
            key_rejected = True  # served below, once the engine is released; the file is untouched
        except StoreBackupFailed as err:
            return _refuse(with_sqlite_code(BACKUP_FAILED_REMEDY, err), EXIT_STORE_UNUSABLE)
        except StoreMigrationFailed as err:
            return _refuse(with_sqlite_code(MIGRATION_FAILED_REMEDY, err), EXIT_STORE_UNUSABLE)
        except StoreError as err:  # StoreUnavailable included
            return _refuse(with_sqlite_code(DATA_DIR_REMEDY, err), EXIT_STORE_UNUSABLE)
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
            _compact(sessions)  # a failure is recorded, never fatal: retried at the next boot
            sweep_chrome_once(lambda: sweep_digest_chrome(sessions))  # once; never raises
            tracing = configure_tracing(settings)  # None, importing nothing, when off
            gateway = build_gateway(
                settings,
                model_config,
                ledger=StoreCostLedger(sessions),
                pricing=pricing,
                on_call=None if tracing is None else tracing.record,
            )
            try:
                services = wire_services(
                    settings,
                    sessions,
                    gateway if tracing is None else tracing.wrap(gateway),
                    model_config,
                    cv_budget_s=budgets.cv_import,
                    score_budget_s=budgets.score,
                    adapt_budget_s=budgets.adapt,
                    extract_budget_s=budgets.extract,
                    answer_budget_s=budgets.answer,
                    watcher=watcher,
                    pricing=pricing,
                    refusals=gateway.meter,
                    employers=employers,
                    careers=careers,
                    ensemble_budgets=budgets.ensemble,
                )
                gate = build_gate(
                    settings,
                    keychain_check(None),
                    probe,
                    routing=model_config,
                    cv_version=services.cv_version,
                    collector=None if tracing is None else tracing.collector,
                )
                cached = shared_gate(gate)  # the app and the background jobs share one cache
                services.worker.start(
                    scorer_ready(
                        cached, settings, routing=model_config, cv_version=services.cv_version
                    )
                )
                stops = []
                resolver_stop = services.start_resolver()  # fed by the Scorer: stopped after it
                try:
                    services.generator.start(generator_ready(cached))  # resumes unfinished jobs
                    stops.append(services.start_watcher(watcher_ready(cached)))
                    return _start_app(cached, serve, services)
                finally:
                    # The Watcher first: it may still be adding Offers. One failing stop must
                    # not skip the others.
                    after = (services.generator.stop, services.worker.stop, resolver_stop)
                    for stop in (*stops, *after):
                        stop_quietly(stop)
            finally:
                stop_quietly(gateway.close)
    finally:
        if tracing is not None:
            tracing.shutdown()  # never raises; before the sink goes, so its count is recorded
        observability.configure(None)
        engine.dispose()
    return _serve_error_mode(settings, KEY_REJECTED_REMEDY, serve, probe, model_config)


def _compact(sessions: StoreSessions) -> None:
    """Run retention and record it; a failure is recorded (its type only), never raised.

    Nothing is then archived or deleted, and the app keeps serving; the next boot retries.
    """
    try:
        compaction = compact_audit_log(sessions)
    except Exception as err:  # retention must never stop the app from serving
        observability.emit(
            COMPACTION_FAILED_EVENT,
            component=Component.STORE,
            level="error",
            payload=observability.describe_error(err),
        )
        return
    if compaction.row_count > 0:
        observability.emit(
            COMPACTED_EVENT,
            component=Component.STORE,
            payload={"row_count": compaction.row_count, "archive_id": compaction.archive_id},
        )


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
        return keychain_check(NO_STORE_REMEDY)
    try:
        state = read_state()
    except StoreKeyRejected:
        return keychain_check(KEY_REJECTED_REMEDY)
    except StoreError:  # StoreUnavailable included
        return keychain_check(DATA_DIR_REMEDY)
    return keychain_check(_SCHEMA_REMEDIES[state])


def _gate_status(
    settings: Settings,
    probe: Probe,
    *,
    malformed: bool = False,
    models_path: Path = DEFAULT_MODELS_PATH,
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
) -> int:
    """Print the three checks, one line each; emits nothing and writes nothing to the store.

    Args:
        settings: The settings.
        probe: Probes the local inference server.
        malformed: ``PROPULSE_DB_KEY`` was set but malformed.
        models_path: The model routing file, naming the local servers to probe.
        providers_path: The hosted endpoints file the routing may name.

    Returns:
        0 when all are green, 1 otherwise or when stdout failed, 5 when the model routing or
        the employer registry is not valid, or a role's own hosted row has no key.
    """
    try:
        routing = load_model_config(models_path, load_endpoints(providers_path))
        load_employers(settings.employers_path)
    except ModelConfigError as err:  # it names an entry, a role or a key only
        return _refuse(str(err), EXIT_MODEL_CONFIG_INVALID)
    missing = missing_key_lines(settings, routing)
    if missing:
        return _refuse("\n".join(missing), EXIT_MODEL_CONFIG_INVALID)
    if settings.db_key is None:
        keychain = keychain_check(_key_remedy(settings, malformed))
        report = build_gate(settings, keychain, probe, routing=routing)()
    else:
        db_path = settings.data_dir / DB_FILE_NAME
        engine = (
            build_engine(db_path, settings.db_key.get_secret_value(), read_only=True)
            if db_path.is_file() and db_path.stat().st_size > 0  # empty: never created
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
    settings: Settings,
    read: Callable[[StoreSessions], T],
    *,
    malformed: bool = False,
) -> tuple[T, None] | tuple[None, int]:
    """Run ``read`` on a read-only engine, disposed afterwards; nothing is migrated or emitted.

    A missing or empty database file is refused before any connection, with the not-created
    remedy, so the reader never creates one. A store that fails the read because its schema
    is not at this app's head is refused with the schema's remedy (start ProPulse to migrate
    it, or update ProPulse) instead of the data-directory one.

    Returns:
        What ``read`` returned, or the exit code after one stderr remedy line: 1 when the key
        is missing, 2 when it does not open the database, 3 when the data directory or the
        store is not usable or not created yet.
    """
    if settings.db_key is None:
        return None, _refuse(_key_remedy(settings, malformed), EXIT_NO_KEY)
    db_path = settings.data_dir / DB_FILE_NAME
    if not db_path.is_file() or db_path.stat().st_size == 0:  # empty: never created
        remedy = NO_STORE_REMEDY if settings.data_dir.is_dir() else DATA_DIR_REMEDY
        return None, _refuse(remedy, EXIT_STORE_UNUSABLE)
    engine = build_engine(db_path, settings.db_key.get_secret_value(), read_only=True)
    try:
        return read(StoreSessions(engine)), None
    except StoreKeyRejected:
        return None, _refuse(KEY_REJECTED_REMEDY, EXIT_KEY_REJECTED)
    except StoreError:  # StoreUnavailable included
        remedy = _store_remedy(lambda: schema_state(engine))
        return None, _refuse(remedy, EXIT_STORE_UNUSABLE)
    finally:
        engine.dispose()


def _store_remedy(read_state: Callable[[], str]) -> str:
    """The remedy for a store that failed a read: its schema's, or the data directory's."""
    try:
        state = read_state()
    except StoreError:
        return DATA_DIR_REMEDY
    return _SCHEMA_REMEDIES.get(state) or DATA_DIR_REMEDY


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
    providers_path: Path = DEFAULT_PROVIDERS_PATH,
    cv_client: CvClientFactory = CvClient,
    offer_client: OfferClientFactory = OfferClient,
    watch_client: WatchClientFactory = WatchClient,
) -> int:
    """Serve, or run one command of the command line.

    The commands are ``audit``, ``gate``, ``cost``, ``cv``, ``offer``, ``criteria`` and
    ``watch``. Arguments are parsed before anything else, so a usage error opens no store.

    Args:
        serve: Runs the API server until shutdown; uvicorn on ``0.0.0.0:8000`` by default.
        argv: The arguments after the program name; none, which serves, by default.
        probe: Probes one local inference server on the given listing paths for the models
            its rows name; the ``httpx`` probe by default.
        models_path: The model routing file; the shipped ``models.toml`` by default. The
            ``cv import`` read timeout is derived from its ``CV_IMPORTER`` row too.
        pricing_path: The pricing file; the shipped ``pricing.toml`` by default.
        providers_path: The hosted endpoints file; the shipped ``providers.toml`` by default.
        cv_client: Builds the ``cv`` command's client of the running app.
        offer_client: Builds the client of the running app for the ``offer`` and ``criteria``
            commands.
        watch_client: Builds the ``watch`` command's client of the running app.

    Returns:
        0 after a clean shutdown, a written report, a green gate or a ``cv``, ``offer`` or
        ``criteria`` action done; 1 when the settings are not valid, the ``audit`` key is
        missing, a report could not be written, the gate is not green or a ``cv``, ``offer``
        or ``criteria`` action failed; 2 when the ``audit`` key does not open the database or
        an ``offer`` or ``criteria`` input is invalid; 3 when the data directory or the store
        is not usable; 4 when the server could not start; 5 when the endpoints, the model
        routing or the pricing is not valid.

    Raises:
        SystemExit: The arguments are invalid (code 2), or ``--help`` was asked (code 0).
    """
    parser = build_parser()
    args = parser.parse_args([] if argv is None else list(argv))
    if args.command == CV_COMMAND:  # a client of the running app: no settings, no store
        return run_cv(args, cv_client, models_path=models_path, providers_path=providers_path)
    if args.command == OFFER_COMMAND:  # likewise: a client, reading the text from stdin
        return run_offer(args, offer_client, models_path=models_path, providers_path=providers_path)
    if args.command == CRITERIA_COMMAND:  # likewise, on the same client
        return run_criteria(args, offer_client)
    if args.command == WATCH_COMMAND:  # likewise: the running app reads the mailbox
        return run_watch(args, watch_client)
    criteria = _criteria(parser, args) if args.command == AUDIT_COMMAND else None
    settings, malformed = _load_settings()
    if settings is None:
        return _refuse(SETTINGS_REMEDY, EXIT_SETTINGS_INVALID)
    if criteria is not None:
        return _query(settings, criteria, as_json=args.json, malformed=malformed)
    if args.command == GATE_COMMAND:
        return _gate_status(
            settings,
            probe,
            malformed=malformed,
            models_path=models_path,
            providers_path=providers_path,
        )
    if args.command == COST_COMMAND:
        return _cost(settings, args.month, malformed=malformed, pricing_path=pricing_path)
    return _serve(
        settings,
        serve,
        probe,
        malformed=malformed,
        models_path=models_path,
        pricing_path=pricing_path,
        providers_path=providers_path,
    )


if __name__ == "__main__":
    raise SystemExit(main(argv=sys.argv[1:]))
