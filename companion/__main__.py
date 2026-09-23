"""Command line: ``uv run python -m companion start`` and ``uv run python -m companion audit``.

Everything after ``audit`` is handed, verbatim, to ``propulse.main audit`` inside the running
container, which parses and validates it; the companion never interprets it.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import Final

from companion import launcher

AUDIT: Final = "audit"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m companion", description="The ProPulse host companion."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("start", help="fetch the key, start the protocol, run Docker Compose")
    commands.add_parser(
        AUDIT,
        help="query the audit log of the running app; see `audit --help`",
        add_help=False,
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run the chosen command.

    The command is chosen by argparse. For ``audit``, every argument after the ``audit``
    token is passed on verbatim, including ``--help``; the container validates them.

    Args:
        argv: The arguments after the program name; ``sys.argv[1:]`` by default.

    Returns:
        The process exit code.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = _parser()
    parsed, extras = parser.parse_known_args(arguments)
    if parsed.command == AUDIT:
        return launcher.audit(arguments[arguments.index(AUDIT) + 1 :])
    if extras:
        parser.error(f"unrecognized arguments: {' '.join(extras)}")
    return launcher.start()


if __name__ == "__main__":
    raise SystemExit(main())
