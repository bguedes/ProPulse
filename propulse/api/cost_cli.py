"""The ``cost [--month YYYY-MM]`` command: the month's spend, the cap, per role and per provider.

The composition root reads the ledger on a read-only engine and hands the result here; this
module parses the arguments and prints through the observability projection. It never opens
the store itself, and emits nothing.
"""

import argparse
from typing import Final

from propulse import observability
from propulse.api.cli_help import FORMATTER, examples
from propulse.domain.cost import MONTH_PATTERN, MonthSpend

COST_COMMAND: Final = "cost"
EXIT_OK: Final = 0
EXIT_OUTPUT_FAILED: Final = 1


def parse_month(value: str) -> str:
    """Parse ``YYYY-MM``; argparse turns the failure into a usage error."""
    if MONTH_PATTERN.fullmatch(value) is None:
        raise argparse.ArgumentTypeError("expected a month as YYYY-MM, for example 2026-09")
    return value


def add_cost_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``cost [--month YYYY-MM]``."""
    cost = commands.add_parser(
        COST_COMMAND,
        help="print the month's model spend, the cap, per role and per provider (read-only)",
        description=(
            "Print the month's spend against the cap, then one line per role, then one per "
            "provider. The app refuses any model call that would pass the cap."
        ),
        epilog=examples("cost", "cost --month 2026-08"),
        formatter_class=FORMATTER,
    )
    cost.add_argument(
        "--month",
        type=parse_month,
        metavar="YYYY-MM",
        help="the UTC month; the current one by default",
    )


def run_cost(spend: MonthSpend) -> int:
    """Print ``spend``.

    Returns:
        0 once the report is written, 1 when stdout failed.
    """
    return EXIT_OK if observability.write_cost_report(spend) else EXIT_OUTPUT_FAILED
