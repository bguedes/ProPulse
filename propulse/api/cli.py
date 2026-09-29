"""The container's command line, as a parser only: no store, no server, no model.

``propulse.main`` parses its arguments with it, and the companion builds the same parser on the
host to parse the pass-through commands and answer ``help`` and ``--help`` without the app
running, so the two agree as long as the image is built from the same checkout.
"""

import argparse
from typing import Final

from propulse.api.audit_cli import add_audit_parser
from propulse.api.cli_help import FORMATTER, examples
from propulse.api.cost_cli import add_cost_parser
from propulse.api.criteria_cli import add_criteria_parser
from propulse.api.cv_cli import add_cv_parser
from propulse.api.offer_cli import add_offer_parser
from propulse.api.watch_cli import add_watch_parser

CONTAINER_PROG: Final = "python -m propulse.main"
GATE_COMMAND: Final = "gate"


def build_parser(prog: str = CONTAINER_PROG) -> argparse.ArgumentParser:
    """Build the command line: no command serves, ``audit`` queries, ``gate`` checks.

    Args:
        prog: The program name the help shows.

    Returns:
        The parser.
    """
    parser = argparse.ArgumentParser(
        prog=prog, description="ProPulse. Without a command, it serves."
    )
    commands = parser.add_subparsers(dest="command")
    add_audit_parser(commands)
    commands.add_parser(
        GATE_COMMAND,
        help="print the first-run checks and the values they resolved (read-only)",
        description=(
            "Print each first-run check (keychain, local model, CV) and the value it resolved; "
            "exit 0 when all pass, 1 otherwise. It needs the app running."
        ),
        epilog=examples(GATE_COMMAND),
        formatter_class=FORMATTER,
    )
    add_cost_parser(commands)
    add_cv_parser(commands)
    add_offer_parser(commands)
    add_criteria_parser(commands)
    add_watch_parser(commands)
    return parser
