"""The hidden Offers' routes (quick fix QF-1), mounted beside the Offer routes.

- ``GET /api/offers?hidden=true`` lists the hidden Offers (Offers whose title and company are
  both lines of a digest's layout, hidden once at boot), newest first, as :data:`OfferSummary`
  items; the default listing's ``meta.chrome_hidden`` counts them, apart from ``meta.hidden``
  (those below the threshold or in a language Bruno does not work in);
- ``POST /api/offers/{ref}/unhide`` shows one again: an ``unhidden`` marker follows its
  ``hidden`` one, and it is back in every list. ``data`` is the Offer. Unhiding a visible Offer
  changes nothing. It requires ``X-ProPulse-Client: app`` or ``cli`` and a same-origin request
  (see :mod:`propulse.api.guard`), like the dream route.

``GET /api/offers/{ref}`` (the detail, and the frontend's deep link) still serves a hidden
Offer, with ``is_hidden: true``; it cannot be hydrated nor generated for until it is unhidden
(409 ``offer_hidden``).
"""

from collections.abc import Callable
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    error_responses,
    ok,
)
from propulse.domain.offers import Offer, OfferDTO
from propulse.ports.errors import OfferInputInvalid

UNHIDE_PATH: Final = "/api/offers/{ref}/unhide"
UNHIDE_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
UNHIDE_ERRORS: Final = error_responses(HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
CHROME_HIDDEN_META: Final = "chrome_hidden"


class HiddenOfferService(Protocol):
    """The hidden Offers; ``propulse.pipeline.hidden_offers.HiddenOfferService`` has them."""

    def list(self) -> list[Offer]:
        """Every hidden Offer, newest number first."""
        ...

    def chrome_hidden_count(self) -> int:
        """How many Offers are hidden as digest chrome."""
        ...

    def unhide(self, ref: UUID | int) -> Offer:
        """Show the Offer again; answer it as now stored."""
        ...


type ParseRef = Callable[[str], UUID | int | None]
type Fail = Callable[[Exception], JSONResponse]
type Describe = Callable[[Offer], OfferDTO]


def hidden_listing(hidden: HiddenOfferService | None, describe: Describe) -> list[dict[str, Any]]:
    """The hidden Offers as list items; none without the service."""
    offers = [] if hidden is None else hidden.list()
    return [describe(offer).to_summary_json() for offer in offers]


def chrome_hidden(hidden: HiddenOfferService | None) -> int:
    """How many Offers are hidden as digest chrome; 0 without the service."""
    return 0 if hidden is None else hidden.chrome_hidden_count()


def add_hidden_routes(
    router: APIRouter,
    hidden: HiddenOfferService,
    *,
    parse_ref: ParseRef,
    fail: Fail,
    describe: Describe,
    envelope: type[Any],
) -> None:
    """Mount ``POST /api/offers/{ref}/unhide`` on ``router``.

    Args:
        router: The Offer router.
        hidden: The hidden Offers.
        parse_ref: ``propulse.api.offers.parse_ref``.
        fail: Maps an error onto the Offer routes' envelope.
        describe: An Offer's DTO, with its server-computed fields.
        envelope: The response model the detail declares.
    """

    def unhide(parsed: UUID | int) -> JSONResponse:
        try:
            data = describe(hidden.unhide(parsed)).to_json()
        except Exception as err:  # every failure becomes an envelope; none leaks a message
            return fail(err)
        return ok(data)

    @router.post(UNHIDE_PATH, response_model=envelope, responses=UNHIDE_ERRORS)
    async def unhide_offer(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, UNHIDE_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return fail(OfferInputInvalid("ref", "an Offer is named by its number or its UUID"))
        return await run_in_threadpool(unhide, parsed)
