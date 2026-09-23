"""Composition root: the only module that constructs concrete adapters and injects them.

Adapters, the API and the Ensemble are wired here and nowhere else.

With no arguments, ``main`` serves. Boot runs in a fixed order:

1. the key gate: without a well-formed ``PROPULSE_DB_KEY`` it exits with a named remedy and
   never generates a key or opens a store;
2. the keyed engine on ``<data_dir>/propulse.db``;
3. schema migrations to ``head``, in-process (AD-22);
4. the audit sink is wired to the store, and ``store.migrated`` records the revision pair;
5. retention: ``audit_log`` rows older than 90 days move into one ``audit_archive`` row, and
   ``store.audit_compacted`` records how many, when there were any;
6. the wait for SIGTERM or SIGINT, a placeholder that story 1.7 replaces with the API server;
7. on the way out the sink is unwired, then the engine is disposed.

``audit [--component NAME] [--since DATE] [--until DATE] [--offer UUID] [--json]`` is the
read-only query command, run inside the container where the key already is. It passes the
same key gate, then reads through a ``query_only`` engine; it never migrates, compacts or
configures the emitter, and emits nothing. Bad arguments are argparse's usage error (exit 2)
and open no store.

Each failure writes one stderr line naming a remedy, never the key and never a host path.
"""

import argparse
import signal
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from pydantic import ValidationError

from propulse import observability
from propulse.adapters.store import (
    StoreAuditQuery,
    StoreAuditSink,
    StoreSessions,
    build_engine,
    compact_audit_log,
    run_migrations,
)
from propulse.config.settings import DB_FILE_NAME, Settings
from propulse.domain.components import Component
from propulse.observability import AuditCriteria
from propulse.observability.query import SINCE_BEFORE_UNTIL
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
EXIT_OUTPUT_FAILED: Final = 1
MIGRATED_EVENT: Final = "store.migrated"
COMPACTED_EVENT: Final = "store.audit_compacted"
AUDIT_COMMAND: Final = "audit"
SINCE_BEFORE_UNTIL_USAGE: Final = "--since must come before --until"
INVALID_CRITERIA: Final = "the audit filters are not valid"
OUT_OF_RANGE: Final = "the date must fall between the years 1000 and 9999, in UTC"
MIN_YEAR: Final = 1000
BOUND_ROUNDING: Final = timedelta(milliseconds=1)
COMPACTION_FAILED_EVENT: Final = "store.audit_compaction_failed"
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
    """Open the keyed store, migrate it, compact old audit rows, then wait.

    The engine is always disposed.

    Args:
        settings: The validated settings.
        wait: Blocks until shutdown; called only after the migrations and retention committed.

    Returns:
        0 after a clean shutdown, 2 when the key does not open the database, 3 when the data
        directory or the store is not usable, retention included.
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
        try:
            compaction = compact_audit_log(sessions)
        except StoreError as err:  # nothing was archived or deleted
            observability.emit(
                COMPACTION_FAILED_EVENT,
                component=Component.STORE,
                level="error",
                payload=observability.describe_error(err),
            )
            return _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
        if compaction.row_count > 0:
            observability.emit(
                COMPACTED_EVENT,
                component=Component.STORE,
                payload={"row_count": compaction.row_count, "archive_id": compaction.archive_id},
            )
        wait()
        return EXIT_OK
    finally:
        observability.configure(None)
        engine.dispose()


def _query(settings: Settings, criteria: AuditCriteria, *, as_json: bool) -> int:
    """Read the matching audit entries on a read-only engine and write the report to stdout.

    Never migrates, compacts or configures the emitter, and emits nothing. A missing database
    file is refused before any connection, so the reader never creates one.

    Args:
        settings: The validated settings.
        criteria: The filters.
        as_json: Full JSON objects instead of human-readable lines.

    Returns:
        0 once the report is written, 1 when stdout failed, 2 when the key does not open the
        database, 3 when the data directory or the store is not usable.
    """
    db_path = settings.data_dir / DB_FILE_NAME
    if not db_path.is_file():
        return _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
    engine = build_engine(db_path, settings.db_key.get_secret_value(), read_only=True)
    try:
        entries = StoreAuditQuery(StoreSessions(engine)).find(criteria)
    except StoreKeyRejected:
        return _refuse(KEY_REJECTED_REMEDY, EXIT_KEY_REJECTED)
    except StoreError:  # StoreUnavailable included
        return _refuse(DATA_DIR_REMEDY, EXIT_STORE_UNUSABLE)
    finally:
        engine.dispose()
    if not observability.write_report(entries, as_json=as_json):
        return EXIT_OUTPUT_FAILED
    return EXIT_OK


def parse_moment(value: str) -> datetime:
    """Parse ``YYYY-MM-DD`` (midnight UTC) or a full ISO-8601 datetime, as UTC.

    A datetime without an offset is taken as UTC; one with an offset is converted to UTC.

    Args:
        value: The command-line value.

    Returns:
        A timezone-aware UTC datetime.

    Raises:
        argparse.ArgumentTypeError: ``value`` is not an ISO-8601 date or datetime, or it falls
            outside years 1000 to 9999 in UTC, where stored timestamps compare as text.
    """
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD or an ISO-8601 datetime") from err
    try:
        if moment.tzinfo is None or moment.utcoffset() is None:
            utc = moment.replace(tzinfo=UTC)
        else:
            utc = moment.astimezone(UTC)
        _ = utc + BOUND_ROUNDING  # the query rounds a bound up by less than this; it must fit
    except OverflowError as err:
        raise argparse.ArgumentTypeError(OUT_OF_RANGE) from err
    if utc.year < MIN_YEAR:
        raise argparse.ArgumentTypeError(OUT_OF_RANGE)
    return utc


def _component(value: str) -> Component:
    """Parse a component name; argparse turns the failure into a usage error."""
    try:
        return Component(value)
    except ValueError as err:
        names = ", ".join(member.value for member in Component)
        raise argparse.ArgumentTypeError(f"expected one of: {names}") from err


def _offer(value: str) -> UUID:
    """Parse an offer id; argparse turns the failure into a usage error."""
    try:
        return UUID(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError("expected a UUID") from err


def build_parser() -> argparse.ArgumentParser:
    """Build the command line: no command serves, ``audit`` queries the audit log."""
    parser = argparse.ArgumentParser(
        prog="python -m propulse.main", description="ProPulse. Without a command, it serves."
    )
    commands = parser.add_subparsers(dest="command")
    audit = commands.add_parser(
        AUDIT_COMMAND,
        help="print audit entries in chronological order (read-only)",
        description="Print the matching audit entries in chronological order, then a count.",
    )
    audit.add_argument("--component", type=_component, metavar="NAME", help="only this one")
    audit.add_argument(
        "--since", type=parse_moment, metavar="DATE", help="from this UTC date or time, included"
    )
    audit.add_argument(
        "--until", type=parse_moment, metavar="DATE", help="before this UTC date or time"
    )
    audit.add_argument("--offer", type=_offer, metavar="UUID", help="only this offer")
    audit.add_argument(
        "--json", action="store_true", help="one full JSON entry per line, detail included"
    )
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


def main(wait: Callable[[], None] = wait_for_shutdown, *, argv: Sequence[str] | None = None) -> int:
    """Serve, or run the ``audit`` query command.

    Arguments are parsed before anything else, so a usage error opens no store.

    Args:
        wait: Blocks until shutdown; ``wait_for_shutdown`` by default.
        argv: The arguments after the program name; none, which serves, by default.

    Returns:
        0 after a clean shutdown or a written report, 1 when the key is missing or malformed
        (or the report could not be written), 2 when the key does not open the database,
        3 when the data directory or the store is not usable.

    Raises:
        SystemExit: The arguments are invalid (code 2), or ``--help`` was asked (code 0).
    """
    parser = build_parser()
    args = parser.parse_args([] if argv is None else list(argv))
    criteria = _criteria(parser, args) if args.command == AUDIT_COMMAND else None
    settings = load_settings()
    if settings is None:
        return _refuse(REMEDY, EXIT_NO_KEY)
    if criteria is not None:
        return _query(settings, criteria, as_json=args.json)
    return _serve(settings, wait)


if __name__ == "__main__":
    raise SystemExit(main(argv=sys.argv[1:]))
