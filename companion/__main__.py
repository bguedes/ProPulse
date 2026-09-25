"""Command line: ``uv run python -m companion <command>``.

The commands: ``start``, ``key``, ``audit``, ``gate``, ``cost``, ``cv``, ``offer``,
``criteria`` and ``watch``. Everything after ``audit``, ``gate``, ``cost``, ``cv``, ``offer``,
``criteria`` or ``watch`` is handed,
verbatim, to the same ``propulse.main`` command inside the running container, which parses and
validates it; the companion never interprets it. ``key set <endpoint>`` (``key set imap`` for
the job-alert mailbox) and ``key list`` are the companion's own: they store and list keys in the
OS keychain, on the host.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import Final

from companion import key_command, launcher

AUDIT: Final = launcher.AUDIT_COMMAND
GATE: Final = launcher.GATE_COMMAND
COST: Final = launcher.COST_COMMAND
CV: Final = launcher.CV_COMMAND
OFFER: Final = launcher.OFFER_COMMAND
CRITERIA: Final = launcher.CRITERIA_COMMAND
WATCH: Final = launcher.WATCH_COMMAND
PASSTHROUGH: Final = (AUDIT, GATE, COST, CV, OFFER, CRITERIA, WATCH)
KEY: Final = key_command.KEY_COMMAND


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m companion", description="The ProPulse host companion."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("start", help="fetch the key, start the protocol, run Docker Compose")
    commands.add_parser(
        KEY,
        help="store a provider's API key (`key set <endpoint>`) or the job-alert mailbox's "
        "credentials (`key set imap`) in the OS keychain, or `key list`; see `key --help`",
        add_help=False,
    )
    commands.add_parser(
        AUDIT,
        help="query the audit log of the running app; see `audit --help`",
        add_help=False,
    )
    commands.add_parser(
        GATE,
        help="print the running app's first-run checks; exit 0 when all pass",
        add_help=False,
    )
    commands.add_parser(
        COST,
        help="print the running app's model spend, cap and per-role breakdown; see `cost --help`",
        add_help=False,
    )
    commands.add_parser(
        CV,
        help="import your CV (`cv import`) or manage its claims; see `cv --help`",
        add_help=False,
    )
    commands.add_parser(
        OFFER,
        help=(
            "add an Offer by hand (text on stdin), list, show, score or adapt Offers; see "
            "`offer --help`"
        ),
        add_help=False,
    )
    commands.add_parser(
        CRITERIA,
        help="show the scoring criteria, or set them from a TOML file on stdin",
        add_help=False,
    )
    commands.add_parser(
        WATCH,
        help="read the job-alert mailbox now (`watch run`), or show the Watcher's state "
        "(`watch status`)",
        add_help=False,
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run the chosen command.

    The command is chosen by argparse. For ``audit``, ``gate``, ``cost``, ``cv``, ``offer``,
    ``criteria`` and ``watch``, every argument after the command token is passed on verbatim,
    including ``--help``; the container validates them.

    Args:
        argv: The arguments after the program name; ``sys.argv[1:]`` by default.

    Returns:
        The process exit code.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = _parser()
    parsed, extras = parser.parse_known_args(arguments)
    if parsed.command in PASSTHROUGH:
        rest = arguments[arguments.index(parsed.command) + 1 :]
        handlers = {
            AUDIT: launcher.audit,
            GATE: launcher.gate,
            COST: launcher.cost,
            CV: launcher.cv,
            OFFER: launcher.offer,
            CRITERIA: launcher.criteria,
            WATCH: launcher.watch,
        }
        return handlers[parsed.command](rest)
    if parsed.command == KEY:
        return key_command.key(arguments[arguments.index(KEY) + 1 :])
    if extras:
        parser.error(f"unrecognized arguments: {' '.join(extras)}")
    return launcher.start()


if __name__ == "__main__":
    raise SystemExit(main())
