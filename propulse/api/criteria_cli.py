"""The ``criteria`` command: ``show``, and ``set``, which reads a TOML file from stdin.

A client of the serving app's criteria endpoints over ``http://127.0.0.1:8000`` (AD-13): it
never opens the store. ``set`` parses the TOML here and sends its fields as JSON; the app
validates them and stores a new version (see ``criteria.example.toml``), or says the current
version is unchanged when they equal it. Criteria are only what
Bruno states: nothing is read from the CV or the network. A refusal is named on stderr: exit 2
for invalid input, 1 for anything else.
"""

import argparse
import json
import sys
import tomllib
from collections.abc import Callable
from typing import Any, Final

from propulse import observability
from propulse.api.cli_help import FORMATTER, examples, powershell_note
from propulse.api.common import INVALID_INPUT
from propulse.api.offer_client import OfferApiError, OfferClient

CRITERIA_COMMAND: Final = "criteria"
CRITERIA_SHOW: Final = "show"
CRITERIA_SET: Final = "set"
MAX_STDIN_BYTES: Final = 100_000
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_INVALID: Final = 2
_UNREADABLE: Final = f"{INVALID_INPUT}: criteria: stdin could not be read"
_TOO_LONG: Final = f"{INVALID_INPUT}: criteria: stdin holds more than {MAX_STDIN_BYTES} bytes"
_NOT_TOML: Final = f"{INVALID_INPUT}: criteria: stdin is not valid UTF-8 TOML"
_NOT_JSON: Final = f"{INVALID_INPUT}: criteria: a value is not text, a number or a list"

type CriteriaClientFactory = Callable[[], OfferClient]
type TextReader = Callable[[int], bytes]


def read_stdin(limit: int) -> bytes:
    """Read at most ``limit`` bytes of stdin, until end of input."""
    return sys.stdin.buffer.read(limit)


def add_criteria_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``criteria show`` and ``criteria set``."""
    criteria = commands.add_parser(
        CRITERIA_COMMAND,
        help="show or set the scoring criteria, through the running app",
        description=(
            "Show or set what the Scorer rates Offers against: locations, work arrangements, "
            "working languages, seniority, sectors, must-haves and nice-to-haves. Setting new "
            "criteria re-scores the Offers. It needs the app running."
        ),
        epilog=examples(
            "criteria show",
            "criteria set < criteria.toml",
            "help criteria set",
        ),
        formatter_class=FORMATTER,
    )
    actions = criteria.add_subparsers(dest="criteria_command", required=True, metavar="ACTION")
    actions.add_parser(
        CRITERIA_SHOW,
        help="show the current criteria",
        description="Print the current criteria version.",
        epilog=examples("criteria show"),
        formatter_class=FORMATTER,
    )
    actions.add_parser(
        CRITERIA_SET,
        help="store a new version from a TOML file on stdin (criteria.example.toml)",
        description=(
            "Read a TOML file on stdin and store it as the new criteria version; start from "
            "criteria.example.toml at the repository root. The Offers are then re-scored. "
            + powershell_note("criteria set < criteria.toml")
        ),
        epilog=examples(
            "criteria set < criteria.toml",
            "criteria set < criteria.example.toml",
        ),
        formatter_class=FORMATTER,
    )


def _refused(line: str, code: int) -> int:
    observability.write_cv_error([line])
    return code


def _parse(read: TextReader) -> dict[str, Any] | int:
    """The TOML on stdin as JSON-ready fields, or the exit code of a refusal on stderr."""
    try:
        raw = read(MAX_STDIN_BYTES + 1)
    except (OSError, ValueError, AttributeError):  # closed or missing stdin
        return _refused(_UNREADABLE, EXIT_INVALID)
    if len(raw) > MAX_STDIN_BYTES:
        return _refused(_TOO_LONG, EXIT_INVALID)
    try:
        fields = tomllib.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):  # the text is never echoed back
        return _refused(_NOT_TOML, EXIT_INVALID)
    try:
        json.dumps(fields, allow_nan=False)
    except (TypeError, ValueError):  # a date or time: not a criteria value
        return _refused(_NOT_JSON, EXIT_INVALID)
    return fields


def run_criteria(
    args: argparse.Namespace,
    client_factory: CriteriaClientFactory,
    *,
    read: TextReader = read_stdin,
) -> int:
    """Run one ``criteria`` action against the running app.

    Args:
        args: The parsed arguments: ``criteria_command``.
        client_factory: Builds the client of the running app.
        read: Reads at most N bytes of stdin; for ``criteria set`` only.

    Returns:
        0 once done; 2 when the criteria are invalid; 1 when the app refused otherwise or could
        not be reached, or stdout failed.
    """
    fields: dict[str, Any] = {}
    if args.criteria_command == CRITERIA_SET:
        parsed = _parse(read)
        if isinstance(parsed, int):
            return parsed
        fields = parsed
    client = client_factory()
    try:
        if args.criteria_command == CRITERIA_SET:
            stored = client.set_criteria(fields)
            outcome = "stored" if stored.created else "unchanged"
            lines = [f"criteria version {stored.current.version} {outcome}"]
        else:
            lines = observability.render_criteria(client.criteria())
    except OfferApiError as err:
        code = EXIT_INVALID if err.code == INVALID_INPUT else EXIT_FAILED
        return _refused(f"{err.code}: {err.message}", code)
    finally:
        client.close()
    return EXIT_OK if observability.write_offer_lines(lines) else EXIT_FAILED
