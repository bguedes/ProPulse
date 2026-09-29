"""The ``watch`` command: ``run`` and ``status`` (story 2.3).

A client of the serving app's Watcher endpoints over ``http://127.0.0.1:8000`` (AD-13): it
never opens the store and never reaches the mailbox itself. ``watch run`` runs the Watcher once
now and prints its status, its counts, one line per digest whose format changed (its ``Date``
header and counts) and, when it is not ``ok``, the remedy; ``watch run --since YYYY-MM-DD``
reads the mailbox from the earlier of that day and the computed one (within
``MAX_LOOKBACK_DAYS``, not in the future); ``watch status`` prints the Source state, the last run
with its digests whose format changed, and the last successful pull. Every line goes through the
observability projection: no Offer text, no URL. A refusal is named on stderr.

Exit codes: 0 once printed, for an ``ok`` or ``unconfigured`` run or a status; 1 for a
degraded, ``format_changed``, ``failed`` or ``interrupted`` run, a refusal, an unreachable app or a
failing stdout.
"""

import argparse
from collections.abc import Callable
from datetime import date
from typing import Final

from propulse import observability
from propulse.api.cli_help import FORMATTER, examples
from propulse.api.offer_client import OfferApiError
from propulse.api.watch_client import WatchClient
from propulse.api.watcher import SINCE_MALFORMED, parse_since
from propulse.domain.watcher import MAX_LOOKBACK_DAYS, QUIET_STATUSES

WATCH_COMMAND: Final = "watch"
WATCH_RUN: Final = "run"
WATCH_STATUS: Final = "status"
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1

type WatchClientFactory = Callable[[], WatchClient]


def add_watch_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``watch run`` and ``watch status``."""
    watch = commands.add_parser(
        WATCH_COMMAND,
        help="run the mailbox Watcher now, or show its state, through the running app",
        description=(
            "The Watcher reads the job-alert emails of your mailbox, read-only, and turns them "
            "into Offers; it also runs on its own schedule. It needs the app running and the "
            "mailbox credentials (`key set imap`)."
        ),
        epilog=examples("watch run", "watch run --since 2026-09-20", "watch status"),
        formatter_class=FORMATTER,
    )
    actions = watch.add_subparsers(dest="watch_command", required=True, metavar="ACTION")
    run = actions.add_parser(
        WATCH_RUN,
        help="read the job-alert mailbox now, then print the run",
        description="Read the job-alert mailbox now, then print what the run found.",
        epilog=examples("watch run", "watch run --since 2026-09-20"),
        formatter_class=FORMATTER,
    )
    run.add_argument(
        "--since",
        type=_day,
        default=None,
        metavar="YYYY-MM-DD",
        help=(
            "also read from this day for this run (at most "
            f"{MAX_LOOKBACK_DAYS} days back, not in the future)"
        ),
    )
    actions.add_parser(
        WATCH_STATUS,
        help="print the Source state, the last run and the last successful pull",
        description="Print the mailbox Source's state, the last run and the last successful pull.",
        epilog=examples("watch status"),
        formatter_class=FORMATTER,
    )


def _day(value: str) -> date:
    """``--since``: a date written ``YYYY-MM-DD``; the app checks its range."""
    try:
        day = parse_since(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(str(err)) from err
    if day is None:  # pragma: no cover - parse_since only returns None for None
        raise argparse.ArgumentTypeError(SINCE_MALFORMED)
    return day


def run_watch(args: argparse.Namespace, client_factory: WatchClientFactory) -> int:
    """Run one ``watch`` action against the running app.

    Returns:
        0 once printed, for an ``ok`` or ``unconfigured`` run or a status; 1 for a degraded or
        ``format_changed`` run, or when the app refused, could not be reached or stdout failed.
    """
    client = client_factory()
    try:
        if args.watch_command == WATCH_RUN:
            report = client.run(getattr(args, "since", None))
            lines = observability.render_watcher_run(report.run, report.remedy)
            code = EXIT_OK if report.run.status in QUIET_STATUSES else EXIT_FAILED
        else:
            lines = observability.render_watcher_state(client.state())
            code = EXIT_OK
    except OfferApiError as err:
        observability.write_cv_error([f"{err.code}: {err.message}"])
        return EXIT_FAILED
    finally:
        client.close()
    return code if observability.write_offer_lines(lines) else EXIT_FAILED
