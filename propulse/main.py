"""Composition root: the only module that constructs concrete adapters and injects them.

Adapters, the API and the Ensemble are wired here and nowhere else. Boot runs in a fixed order:

1. the key gate: without a well-formed ``PROPULSE_DB_KEY`` it exits with a named remedy and
   never generates a key or opens a store;
2. the keyed engine on ``<data_dir>/propulse.db``;
3. schema migrations to ``head``, in-process (AD-22);
4. the audit sink is wired to the store, and ``store.migrated`` records the revision pair;
5. the wait for SIGTERM or SIGINT, a placeholder that story 1.7 replaces with the API server;
6. on the way out the sink is unwired, then the engine is disposed.

Each boot failure writes one stderr line naming a remedy, never the key and never a host path.
"""

import signal
import sys
import threading
from collections.abc import Callable
from typing import Final

from pydantic import ValidationError

from propulse import observability
from propulse.adapters.store import StoreAuditSink, StoreSessions, build_engine, run_migrations
from propulse.config.settings import DB_FILE_NAME, Settings
from propulse.domain.components import Component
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
EXIT_OK: Final = 0
EXIT_NO_KEY: Final = 1
EXIT_KEY_REJECTED: Final = 2
EXIT_STORE_UNUSABLE: Final = 3
MIGRATED_EVENT: Final = "store.migrated"
SHUTDOWN_SIGNALS: Final = (signal.SIGTERM, signal.SIGINT)
_WAIT_POLL_SECONDS: Final = 0.5


def load_settings() -> Settings | None:
    """Read the settings, or return ``None`` when the key is missing or malformed.

    The validation error is deliberately dropped: its text can echo the rejected value.
    """
    try:
        return Settings()
    except ValidationError:
        return None


def wait_for_shutdown(stop: threading.Event | None = None) -> None:
    """Block until SIGTERM or SIGINT arrives, then restore the previous handlers.

    Args:
        stop: The event the handlers set; a fresh one by default. Setting it ends the wait.
    """
    event = threading.Event() if stop is None else stop
    previous = {sig: signal.getsignal(sig) for sig in SHUTDOWN_SIGNALS}

    def _handle(signum: int, frame: object) -> None:
        event.set()

    for sig in SHUTDOWN_SIGNALS:
        signal.signal(sig, _handle)
    try:
        while not event.wait(_WAIT_POLL_SECONDS):
            pass
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _refuse(remedy: str, code: int) -> int:
    """Write one remedy line to stderr and return the exit code."""
    sys.stderr.write(f"{remedy}\n")
    sys.stderr.flush()
    return code


def _serve(settings: Settings, wait: Callable[[], None]) -> int:
    """Open the keyed store, migrate it to head, then wait; the engine is always disposed.

    Args:
        settings: The validated settings.
        wait: Blocks until shutdown; called only after the migrations committed.

    Returns:
        0 after a clean shutdown, 2 when the key does not open the database, 3 when the data
        directory or the store is not usable.
    """
    engine = build_engine(settings.data_dir / DB_FILE_NAME, settings.db_key.get_secret_value())
    try:
        try:
            from_revision, to_revision = run_migrations(engine)
        except StoreKeyRejected:
            return _refuse(KEY_REJECTED_REMEDY, EXIT_KEY_REJECTED)
        except StoreError:  # StoreUnavailable included
            return _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
        sessions = StoreSessions(engine)  # the one instance: later wiring shares it too
        observability.configure(StoreAuditSink(sessions))
        observability.emit(
            MIGRATED_EVENT,
            component=Component.STORE,
            payload={"from_revision": from_revision, "to_revision": to_revision},
        )
        wait()
        return EXIT_OK
    finally:
        observability.configure(None)
        engine.dispose()


def main(wait: Callable[[], None] = wait_for_shutdown) -> int:
    """Gate on the database key, open and migrate the store, then run until told to stop.

    Args:
        wait: Blocks until shutdown; ``wait_for_shutdown`` by default.

    Returns:
        0 after a clean shutdown, 1 when the key is missing or malformed, 2 when it does not
        open the database, 3 when the data directory or the store is not usable.
    """
    settings = load_settings()
    if settings is None:
        return _refuse(REMEDY, EXIT_NO_KEY)
    return _serve(settings, wait)


if __name__ == "__main__":
    raise SystemExit(main())
