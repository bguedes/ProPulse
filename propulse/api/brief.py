"""The Application Brief's read (story 3.9A): ``GET /api/offers/{ref}/brief``.

``data`` is a :class:`~propulse.domain.brief.BriefView`, an API-only projection read from the
store alone by the injected :class:`BriefService` (``pipeline.brief.BriefReader``): no model
call, no write, no network. Every part the Offer lacks, or that cannot be read, is ``null``;
the reader records the latter by the error's type.

Errors reuse the Offer routes' codes (:data:`propulse.api.offers.ERRORS`): ``invalid_input``
(422, a malformed ``ref``), ``offer_not_found`` (404), ``store_unavailable`` (500, the Offer
itself could not be read) and, for anything unexpected, ``offer_failed`` (500), no message
leaked.
"""

from typing import Final, Protocol
from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from propulse.api.common import ok
from propulse.api.envelope import Envelope
from propulse.api.offers import BAD_REF, READ_ERRORS, error_response, parse_ref
from propulse.domain.brief import BriefView
from propulse.ports.errors import OfferInputInvalid

BRIEF_PATH: Final = "/api/offers/{ref}/brief"


class BriefService(Protocol):
    """Reads an Offer's Brief; ``propulse.pipeline.brief.BriefReader`` has it."""

    def brief(self, ref: UUID | int) -> BriefView:
        """The Brief of the Offer ``ref``."""
        ...


class BriefViewEnvelope(Envelope[BriefView]):
    """The envelope of ``GET /api/offers/{ref}/brief``."""


def _read(service: BriefService, ref: UUID | int) -> JSONResponse:
    try:
        view = service.brief(ref)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(view.model_dump(mode="json"))


def build_brief_router(service: BriefService) -> APIRouter:
    """Build the Brief route around ``service``; the blocking read runs in the thread pool."""
    router = APIRouter()

    @router.get(BRIEF_PATH, response_model=BriefViewEnvelope, responses=READ_ERRORS)
    def get_brief(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
        return _read(service, parsed)

    return router
