"""The ``offer`` command: ``add --url U --title T --company C [--location L]``, ``show``, ``list``.

``offer add`` reads the Offer's full text from stdin until end of input. It is a client of the
serving app's Offer endpoints over ``http://127.0.0.1:8000`` (AD-13): it never opens the store
and never fetches the URL. Every line it prints goes through the observability projection; the
Offer's text never reaches stdout. A refusal is named on stderr: exit 2 for invalid input, 1
for anything else.
"""

import argparse
import sys
from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.api.offer_client import OfferApiError, OfferClient
from propulse.api.offers import INVALID_INPUT, parse_ref
from propulse.pipeline.manual_offer import MAX_TEXT_LENGTH

OFFER_COMMAND: Final = "offer"
OFFER_ADD: Final = "add"
OFFER_SHOW: Final = "show"
OFFER_LIST: Final = "list"
UTF8_BOM_BYTES: Final = 3
MAX_STDIN_BYTES: Final = 4 * MAX_TEXT_LENGTH + UTF8_BOM_BYTES
"""The most UTF-8 bytes a valid text can take, plus 3 for a leading BOM (which is dropped);
one byte more is already too long."""
EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_INVALID: Final = 2
_TOO_LONG: Final = f"{INVALID_INPUT}: text: must be 1 to {MAX_TEXT_LENGTH} characters"
_NOT_UTF8: Final = f"{INVALID_INPUT}: text: stdin is not UTF-8 text"
_UNREADABLE: Final = f"{INVALID_INPUT}: text: stdin could not be read"

type OfferClientFactory = Callable[[], OfferClient]
type TextReader = Callable[[int], bytes]


def offer_ref(value: str) -> UUID | int:
    """Parse an Offer's number or UUID; argparse turns the failure into a usage error."""
    parsed = parse_ref(value)
    if parsed is None:
        raise argparse.ArgumentTypeError("expected an Offer number or a UUID")
    return parsed


def read_stdin(limit: int) -> bytes:
    """Read at most ``limit`` bytes of stdin, until end of input."""
    return sys.stdin.buffer.read(limit)


def add_offer_parser(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add ``offer add``, ``offer show N|UUID`` and ``offer list``."""
    offer = commands.add_parser(
        OFFER_COMMAND,
        help="add an Offer by hand, or read Offers, through the running app",
        description="Clients of the running app's Offer endpoints; they never open the store.",
    )
    actions = offer.add_subparsers(dest="offer_command", required=True)
    adder = actions.add_parser(
        OFFER_ADD, help="add an Offer; its full text is read from stdin until end of input"
    )
    adder.add_argument("--url", required=True, help="the apply URL; it is never fetched")
    adder.add_argument("--title", required=True, help="the job title")
    adder.add_argument("--company", required=True, help="the hiring company")
    adder.add_argument("--location", default=None, help="where the job is")
    shower = actions.add_parser(OFFER_SHOW, help="show one Offer, by number or UUID")
    shower.add_argument("ref", type=offer_ref, help="its number, from `offer list`, or its UUID")
    actions.add_parser(OFFER_LIST, help="list every Offer, newest first")


def _refused(line: str, code: int) -> int:
    observability.write_cv_error([line])
    return code


def _read_text(read: TextReader) -> str | int:
    """The text on stdin, or the exit code of a refusal already named on stderr."""
    try:
        raw = read(MAX_STDIN_BYTES + 1)
    except (OSError, ValueError, AttributeError):  # closed or missing stdin
        return _refused(_UNREADABLE, EXIT_INVALID)
    if len(raw) > MAX_STDIN_BYTES:
        return _refused(_TOO_LONG, EXIT_INVALID)
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _refused(_NOT_UTF8, EXIT_INVALID)


def _written(lines: list[str]) -> int:
    return EXIT_OK if observability.write_offer_lines(lines) else EXIT_FAILED


def _add(client: OfferClient, args: argparse.Namespace, text: str) -> int:
    offer, created = client.add(
        url=args.url, title=args.title, company=args.company, location=args.location, text=text
    )
    return _written([observability.render_offer_added(offer, created=created)])


def run_offer(
    args: argparse.Namespace, client_factory: OfferClientFactory, *, read: TextReader = read_stdin
) -> int:
    """Run one ``offer`` action against the running app.

    Args:
        args: The parsed arguments: ``offer_command``, then its own.
        client_factory: Builds the client of the running app.
        read: Reads at most N bytes of stdin; for ``offer add`` only.

    Returns:
        0 once done; 2 when the input is invalid; 1 when the app refused otherwise or could
        not be reached, or stdout failed.
    """
    text = ""
    if args.offer_command == OFFER_ADD:
        read_or_code = _read_text(read)
        if isinstance(read_or_code, int):
            return read_or_code
        text = read_or_code
    client = client_factory()
    try:
        if args.offer_command == OFFER_ADD:
            return _add(client, args, text)
        if args.offer_command == OFFER_SHOW:
            return _written(observability.render_offer(client.get(args.ref)))
        return _written(observability.render_offers(client.list()))
    except OfferApiError as err:
        code = EXIT_INVALID if err.code == INVALID_INPUT else EXIT_FAILED
        return _refused(f"{err.code}: {err.message}", code)
    finally:
        client.close()
