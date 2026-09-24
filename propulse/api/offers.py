"""The Offer endpoints, behind the first-run gate (story 2.10).

- ``POST /api/offers`` adds a manual Offer: 201 when created, 200 with the existing Offer when
  it duplicates one; ``data`` is ``{"created": bool, "offer": OfferDTO}``;
- ``GET /api/offers/{ref}`` reads one Offer by its UUID or its number;
- ``GET /api/offers`` lists every Offer, newest number first.

``POST`` requires the header ``X-ProPulse-Client: cli``, like every state-changing route. The
work is done by an :class:`OfferService` the composition root injects, so this ring never
imports an adapter. Errors use the ``{ok, data, error, meta}`` envelope: ``invalid_input``
(422, the message naming the field; a malformed ``ref`` included), ``offer_not_found`` (404, a
well-formed ``ref`` that names no Offer), ``store_unavailable`` (500),
and, for anything unexpected, ``offer_failed`` (500) with no message leaked. A server-computed
field an Offer does not have yet is omitted, not null.
"""

from collections.abc import Callable
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

from propulse.api.cv import CLIENT_HEADER, CLIENT_VALUE, FORBIDDEN_MESSAGE, NO_STORE, STORE_FAILED
from propulse.domain.offers import Offer, OfferAddOutcome, OfferDTO
from propulse.ports.errors import OfferInputInvalid, OfferNotFound, StoreError

OFFERS_PATH: Final = "/api/offers"
OFFER_PATH: Final = "/api/offers/{ref}"
INVALID_INPUT: Final = "invalid_input"
OFFER_NOT_FOUND: Final = "offer_not_found"
OFFER_FAILED_MESSAGE: Final = "the Offer could not be handled: check the app's output"
HTTP_OK: Final = 200
HTTP_CREATED: Final = 201
HTTP_FORBIDDEN: Final = 403
HTTP_NOT_FOUND: Final = 404
HTTP_INVALID: Final = 422
HTTP_ERROR: Final = 500
MAX_BODY_BYTES: Final = 1_000_000
"""Far above the largest valid body: 100 000 characters of text, at most 4 bytes each, fit."""
_BAD_REF: Final = "an Offer is named by its number or its UUID"
MAX_DISPLAY_NO: Final = 2**63 - 1
"""The largest number SQLite can hold; a larger one names no Offer."""
_NOT_JSON: Final = "must be a JSON object"


class OfferService(Protocol):
    """What the endpoints need; ``propulse.pipeline.manual_offer.ManualOfferService`` has it."""

    def add(
        self, *, url: str, title: str, company: str, location: str | None, text: str
    ) -> OfferAddOutcome:
        """Validate and store a manual Offer, or return the one it duplicates."""
        ...

    def get(self, ref: UUID | int) -> Offer:
        """One Offer by id or number."""
        ...

    def list(self) -> list[Offer]:
        """Every Offer, newest number first."""
        ...


class ManualOfferBody(BaseModel):
    """The body of ``POST /api/offers``; limits are checked by the service."""

    model_config = ConfigDict(extra="forbid")

    url: StrictStr
    title: StrictStr
    company: StrictStr
    location: StrictStr | None = None
    text: StrictStr = Field(repr=False)


# The error codes, by exception type; the first match wins.
ERRORS: Final[tuple[tuple[type[Exception], str, int], ...]] = (
    (OfferInputInvalid, INVALID_INPUT, HTTP_INVALID),
    (OfferNotFound, OFFER_NOT_FOUND, HTTP_NOT_FOUND),
    (StoreError, "store_unavailable", HTTP_ERROR),
)


def _body(*, ok: bool, data: object = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": ok, "data": data, "error": error, "meta": {}}


def _failure(code: str, message: str, status: int) -> JSONResponse:
    error = {"code": code, "message": message}
    return JSONResponse(_body(ok=False, error=error), status_code=status, headers=NO_STORE)


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope; a store or unexpected error leaks no message."""
    for kind, code, status in ERRORS:
        if isinstance(err, kind):
            message = STORE_FAILED if isinstance(err, StoreError) else str(err)
            return _failure(code, message, status)
    return _failure("offer_failed", OFFER_FAILED_MESSAGE, HTTP_ERROR)


def _guarded(call: Callable[[], object], status: int = HTTP_OK) -> JSONResponse:
    try:
        data = call()
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return JSONResponse(_body(ok=True, data=data), status_code=status, headers=NO_STORE)


def offer_json(offer: Offer) -> dict[str, Any]:
    """The API form of ``offer``: its DTO, unset server-computed fields omitted."""
    return OfferDTO.of(offer).to_json()


def parse_ref(value: str) -> UUID | int | None:
    """An Offer's number (digits, at most 2**63-1) or UUID; ``None`` when ``value`` is neither."""
    if value.isascii() and value.isdigit():
        number = int(value)
        return number if number <= MAX_DISPLAY_NO else None
    try:
        return UUID(value)
    except ValueError:
        return None


def _invalid_body(err: ValidationError) -> OfferInputInvalid:
    """Name the first offending field of the body."""
    first = err.errors(include_input=False)[0]
    location = first.get("loc", ())
    kind = first.get("type")
    if not location or kind == "json_invalid":
        return OfferInputInvalid("body", _NOT_JSON)
    reasons = {"extra_forbidden": "is not allowed", "missing": "is required"}
    return OfferInputInvalid(str(location[0]), reasons.get(kind, "must be a string"))


def _add(service: OfferService, body: ManualOfferBody) -> JSONResponse:
    try:
        outcome = service.add(
            url=body.url,
            title=body.title,
            company=body.company,
            location=body.location,
            text=body.text,
        )
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    data = {"created": outcome.created, "offer": offer_json(outcome.offer)}
    status = HTTP_CREATED if outcome.created else HTTP_OK
    return JSONResponse(_body(ok=True, data=data), status_code=status, headers=NO_STORE)


def build_offers_router(service: OfferService) -> APIRouter:
    """Build the Offer routes around ``service``.

    Args:
        service: The injected Offer service.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    @router.post(OFFERS_PATH)
    async def add(request: Request) -> JSONResponse:
        if request.headers.get(CLIENT_HEADER) != CLIENT_VALUE:
            return _failure("forbidden", FORBIDDEN_MESSAGE, HTTP_FORBIDDEN)
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return error_response(OfferInputInvalid("body", "is too large"))
        try:
            body = ManualOfferBody.model_validate_json(raw)
        except ValidationError as err:  # the input is never echoed back
            return error_response(_invalid_body(err))
        return await run_in_threadpool(_add, service, body)

    @router.get(OFFERS_PATH)
    def list_offers() -> JSONResponse:
        return _guarded(lambda: [offer_json(offer) for offer in service.list()])

    @router.get(OFFER_PATH)
    def get_offer(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", _BAD_REF))
        return _guarded(lambda: offer_json(service.get(parsed)))

    return router
