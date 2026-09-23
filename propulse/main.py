"""Composition root: the only module that constructs concrete adapters and injects them.

Adapters, the API and the Ensemble are wired here and nowhere else. For now it only gates on
the database key: without a well-formed ``PROPULSE_DB_KEY`` it exits with a named remedy and
never generates a key or opens a store. With one, it waits for SIGTERM or SIGINT, a
placeholder that story 1.7 replaces with the API server.
"""

import signal
import sys
import threading
from collections.abc import Callable
from typing import Final

from pydantic import ValidationError

from propulse.config.settings import Settings

REMEDY: Final = (
    "PROPULSE_DB_KEY is not set: start ProPulse with `uv run python -m companion start`, "
    "not `docker compose up`"
)
EXIT_OK: Final = 0
EXIT_NO_KEY: Final = 1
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


def main(wait: Callable[[], None] = wait_for_shutdown) -> int:
    """Gate on the database key, then run until told to stop.

    Args:
        wait: Blocks until shutdown; ``wait_for_shutdown`` by default.

    Returns:
        0 after a clean shutdown, 1 when the key is missing or malformed.
    """
    if load_settings() is None:
        sys.stderr.write(f"{REMEDY}\n")
        sys.stderr.flush()
        return EXIT_NO_KEY
    wait()
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
