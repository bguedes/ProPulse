"""The ``audit`` command's arguments: component, dates, offer and ``--json``.

Only parsing lives here; the composition root runs the query on a read-only engine.
"""

import argparse
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from propulse.api.cli_help import FORMATTER, examples
from propulse.domain.components import Component

AUDIT_COMMAND: Final = "audit"
OUT_OF_RANGE: Final = "the date must fall between the years 1000 and 9999, in UTC"
MIN_YEAR: Final = 1000
BOUND_ROUNDING: Final = timedelta(milliseconds=1)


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


def add_audit_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``audit [--component NAME] [--since DATE] [--until DATE] [--offer UUID] [--json]``."""
    audit = commands.add_parser(
        AUDIT_COMMAND,
        help="print audit entries in chronological order (read-only)",
        description=(
            "Print the matching audit entries in chronological order, then a count. Every "
            "automated action writes one; no entry carries Offer or CV text. It reads the store "
            "of the running app, read-only."
        ),
        epilog=examples(
            "audit",
            "audit --since 2026-09-01 --component scorer",
            "audit --offer 01a0d790-8f4b-77e2-ae9d-67871997428d --json",
        ),
        formatter_class=FORMATTER,
    )
    audit.add_argument("--component", type=_component, metavar="NAME", help="only this one")
    audit.add_argument(
        "--since", type=parse_moment, metavar="DATE", help="from this UTC date or time, included"
    )
    audit.add_argument(
        "--until", type=parse_moment, metavar="DATE", help="before this UTC date or time, excluded"
    )
    audit.add_argument("--offer", type=_offer, metavar="UUID", help="only this offer")
    audit.add_argument(
        "--json", action="store_true", help="one full JSON entry per line, detail included"
    )
