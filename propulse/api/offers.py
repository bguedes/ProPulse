"""The Offer endpoints, behind the first-run gate (stories 2.10 and 2.4).

- ``POST /api/offers`` adds a manual Offer: 201 when created, 200 with the existing Offer when
  it duplicates one; ``data`` is ``{"created": bool, "offer": OfferDTO}``;
- ``GET /api/offers/{ref}`` reads one Offer by its UUID or its number, its full text included;
- ``GET /api/offers`` is the default queue: unscored Offers and those scored at or above the
  threshold, by Score, highest first, unscored last, leaving out any Offer that requires a
  language outside the working languages; ``meta.hidden`` counts those left out. ``?all=true``
  lists every Offer. The list items are :data:`OfferSummary`: an Offer without ``description``;
- ``PUT /api/offers/{ref}/dream`` takes ``{"is_dream": bool}`` and answers the Offer (story
  2.6). It requires ``X-ProPulse-Client: app`` or ``cli`` and refuses a ``Sec-Fetch-Site`` other
  than ``same-origin`` (see :mod:`propulse.api.guard`); a change is recorded as
  ``offer.dream_changed``, by Bruno;
- ``POST /api/offers/{ref}/score`` scores one Offer now; ``?force=true`` calls the model even
  for inputs already scored. ``data`` is ``{"status", "cache_hit", "offer": OfferDTO}``.

``POST`` requires the header ``X-ProPulse-Client: cli``. The two ``GET`` routes and the dream
route declare their response envelopes, so the frontend's generated types name them. The
work is done by an :class:`OfferService` and an :class:`OfferScoringService` the composition
root injects, so this ring never imports an adapter. Errors use the ``{ok, data, error, meta}``
envelope: ``invalid_input`` (422, the message naming the field; a malformed ``ref`` included),
``offer_not_found`` (404, a well-formed ``ref`` that names no Offer), ``criteria_missing`` and
``no_cv_imported`` (409, naming the command that fixes it), ``cost_cap_exceeded`` (503, the
Scorer's call was held back), ``scoring_failed`` (503), ``store_unavailable`` (500), and, for
anything unexpected, ``offer_failed`` (500) with no message leaked. A server-computed field an
Offer does not have yet is omitted, not null.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictStr,
    ValidationError,
)

from propulse.api import guard
from propulse.api.cv import (
    APP_CLIENT_VALUE,
    CLIENT_HEADER,
    CLIENT_VALUE,
    FORBIDDEN_MESSAGE,
    NO_STORE,
    STORE_FAILED,
)
from propulse.api.envelope import ApiError, ErrorEnvelope
from propulse.domain.offers import Offer, OfferAddOutcome, OfferDTO, OfferSummary
from propulse.domain.scoring import OfferScore, describe
from propulse.pipeline.results import StageResult
from propulse.ports.errors import (
    CriteriaMissing,
    NoCvImported,
    OfferInputInvalid,
    OfferNotFound,
    StoreError,
)

OFFERS_PATH: Final = "/api/offers"
OFFER_PATH: Final = "/api/offers/{ref}"
SCORE_PATH: Final = "/api/offers/{ref}/score"
DREAM_PATH: Final = "/api/offers/{ref}/dream"
DREAM_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
DREAM_BODY_MESSAGE: Final = 'the body must be exactly {"is_dream": true | false}'
MAX_DREAM_BODY_BYTES: Final = 1_000
INVALID_INPUT: Final = "invalid_input"
OFFER_NOT_FOUND: Final = "offer_not_found"
CRITERIA_MISSING: Final = "criteria_missing"
COST_CAP_EXCEEDED: Final = "cost_cap_exceeded"
SCORING_FAILED: Final = "scoring_failed"
OFFER_FAILED_MESSAGE: Final = "the Offer could not be handled: check the app's output"
HTTP_OK: Final = 200
HTTP_CREATED: Final = 201
HTTP_FORBIDDEN: Final = 403
HTTP_NOT_FOUND: Final = 404
HTTP_CONFLICT: Final = 409
HTTP_INVALID: Final = 422
HTTP_ERROR: Final = 500
HTTP_UNAVAILABLE: Final = 503
MAX_BODY_BYTES: Final = 1_000_000
"""Far above the largest valid body: 100 000 characters of text, at most 4 bytes each, fit."""
_BAD_REF: Final = "an Offer is named by its number or its UUID"
MAX_DISPLAY_NO: Final = 2**63 - 1
"""The largest number SQLite can hold; a larger one names no Offer."""
_NOT_JSON: Final = "must be a JSON object"
_BAD_FLAG: Final = "must be true or false"
_TRUE: Final = frozenset({"true", "1"})
_FALSE: Final = frozenset({"false", "0"})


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

    def set_dream(self, ref: UUID | int, is_dream: bool) -> Offer:
        """File the Offer as a dream role, or take it out; answer it as stored."""
        ...


class OfferScoringService(Protocol):
    """What scoring offers the endpoints; ``propulse.pipeline.offer_scoring.OfferScoring``."""

    def describe(self, offer: Offer) -> OfferDTO:
        """``offer`` with its server-computed fields."""
        ...

    def queue(self, *, include_all: bool = False) -> tuple[list[OfferDTO], int]:
        """The default queue, or every Offer, and how many the queue left out."""
        ...

    def score(
        self, offer: Offer, *, force: bool = False
    ) -> tuple[StageResult[OfferScore], OfferDTO]:
        """Score ``offer`` now, then describe it."""
        ...


class ManualOfferBody(BaseModel):
    """The body of ``POST /api/offers``; limits are checked by the service."""

    model_config = ConfigDict(extra="forbid")

    url: StrictStr
    title: StrictStr
    company: StrictStr
    location: StrictStr | None = None
    text: StrictStr = Field(repr=False)


class DreamChoice(BaseModel):
    """The body of ``PUT /api/offers/{ref}/dream``."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    is_dream: StrictBool


class OfferListEnvelope(BaseModel):
    """The envelope of ``GET /api/offers``; ``meta.hidden`` counts the Offers left out."""

    ok: bool
    data: list[OfferSummary] | None
    error: ApiError | None
    meta: dict[str, JsonValue]


class OfferEnvelope(BaseModel):
    """The envelope of ``GET /api/offers/{ref}`` and ``PUT /api/offers/{ref}/dream``."""

    ok: bool
    data: OfferDTO | None
    error: ApiError | None
    meta: dict[str, JsonValue]


READ_ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    status: {"model": ErrorEnvelope} for status in (HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
}
DREAM_ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    status: {"model": ErrorEnvelope}
    for status in (HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
}
DREAM_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": DreamChoice.model_json_schema()}},
    }
}


# The error codes, by exception type; the first match wins.
ERRORS: Final[tuple[tuple[type[Exception], str, int], ...]] = (
    (OfferInputInvalid, INVALID_INPUT, HTTP_INVALID),
    (OfferNotFound, OFFER_NOT_FOUND, HTTP_NOT_FOUND),
    (CriteriaMissing, CRITERIA_MISSING, HTTP_CONFLICT),
    (NoCvImported, "no_cv_imported", HTTP_CONFLICT),
    (StoreError, "store_unavailable", HTTP_ERROR),
)


def _body(*, ok: bool, data: object = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": ok, "data": data, "error": error, "meta": {}}


def _listing(data: object, hidden: int) -> JSONResponse:
    body = {"ok": True, "data": data, "error": None, "meta": {"hidden": hidden}}
    return JSONResponse(body, headers=NO_STORE)


def _failure(code: str, message: str, status: int) -> JSONResponse:
    error = {"code": code, "message": message}
    return JSONResponse(_body(ok=False, error=error), status_code=status, headers=NO_STORE)


def classify(err: Exception) -> tuple[str, str, int]:
    """The error code, displayable message and HTTP status of a service error.

    A store or unexpected error leaks no message.
    """
    for kind, code, status in ERRORS:
        if isinstance(err, kind):
            message = STORE_FAILED if isinstance(err, StoreError) else str(err)
            return code, message, status
    return "offer_failed", OFFER_FAILED_MESSAGE, HTTP_ERROR


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope; a store or unexpected error leaks no message."""
    return _failure(*classify(err))


def _guarded(call: Callable[[], object], status: int = HTTP_OK) -> JSONResponse:
    try:
        data = call()
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return JSONResponse(_body(ok=True, data=data), status_code=status, headers=NO_STORE)


type Clock = Callable[[], datetime]


def _system_clock() -> datetime:
    return datetime.now(UTC)


def offer_json(
    offer: Offer, scoring: OfferScoringService | None = None, clock: Clock = _system_clock
) -> dict[str, Any]:
    """The API form of ``offer``: its DTO, unset server-computed fields omitted.

    Without ``scoring``, the DTO is unscored, its age computed against ``clock``.
    """
    dto = describe(offer, now=clock()) if scoring is None else scoring.describe(offer)
    return dto.to_json()


def _listed(
    service: OfferService,
    scoring: OfferScoringService | None,
    clock: Clock,
    *,
    include_all: bool,
) -> JSONResponse:
    try:
        if scoring is None:
            now = clock()
            unscored = [describe(offer, now=now) for offer in service.list()]
            return _listing([dto.to_summary_json() for dto in unscored], 0)
        offers, hidden = scoring.queue(include_all=include_all)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return _listing([dto.to_summary_json() for dto in offers], hidden)


def parse_flag(value: str | None) -> bool | None:
    """A query flag: absent or ``false``/``0`` is off, ``true``/``1`` is on; else ``None``."""
    if value is None or value.lower() in _FALSE:
        return False
    return True if value.lower() in _TRUE else None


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


def _add(
    service: OfferService, scoring: OfferScoringService | None, body: ManualOfferBody
) -> JSONResponse:
    try:
        outcome = service.add(
            url=body.url,
            title=body.title,
            company=body.company,
            location=body.location,
            text=body.text,
        )
        offer = offer_json(outcome.offer, scoring)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    data = {"created": outcome.created, "offer": offer}
    status = HTTP_CREATED if outcome.created else HTTP_OK
    return JSONResponse(_body(ok=True, data=data), status_code=status, headers=NO_STORE)


def _score(
    service: OfferService, scoring: OfferScoringService, ref: UUID | int, *, force: bool
) -> JSONResponse:
    try:
        result, dto = scoring.score(service.get(ref), force=force)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    if result.status == "degraded":
        return _failure(COST_CAP_EXCEEDED, result.reason or "", HTTP_UNAVAILABLE)
    if result.status == "failed":
        return _failure(SCORING_FAILED, result.reason or "", HTTP_UNAVAILABLE)
    data = {"status": result.status, "cache_hit": result.cache_hit, "offer": dto.to_json()}
    return JSONResponse(_body(ok=True, data=data), headers=NO_STORE)


def parse_dream(raw: bytes) -> DreamChoice | None:
    """The choice in ``raw``, or ``None`` when it is not exactly ``{is_dream}`` with a bool."""
    if len(raw) > MAX_DREAM_BODY_BYTES:
        return None
    try:
        return DreamChoice.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def build_offers_router(
    service: OfferService,
    scoring: OfferScoringService | None = None,
    *,
    clock: Clock = _system_clock,
) -> APIRouter:
    """Build the Offer routes around ``service``.

    Args:
        service: The injected Offer service.
        scoring: The injected scoring service; without it, Offers are listed unscored and
            newest first, and the score route is absent.
        clock: The current UTC time, for the age of an unscored listing (without ``scoring``).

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
        return await run_in_threadpool(_add, service, scoring, body)

    @router.get(OFFERS_PATH, response_model=OfferListEnvelope, responses=READ_ERRORS)
    def list_offers(all: str | None = None) -> JSONResponse:
        include_all = parse_flag(all)
        if include_all is None:
            return error_response(OfferInputInvalid("all", _BAD_FLAG))
        return _listed(service, scoring, clock, include_all=include_all)

    @router.get(OFFER_PATH, response_model=OfferEnvelope, responses=READ_ERRORS)
    def get_offer(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", _BAD_REF))
        return _guarded(lambda: offer_json(service.get(parsed), scoring, clock))

    @router.put(
        DREAM_PATH, response_model=OfferEnvelope, responses=DREAM_ERRORS, openapi_extra=DREAM_BODY
    )
    async def set_dream(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, DREAM_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", _BAD_REF))
        choice = parse_dream(await request.body())
        if choice is None:
            return _failure(INVALID_INPUT, DREAM_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(
            _guarded,
            lambda: offer_json(service.set_dream(parsed, choice.is_dream), scoring, clock),
        )

    if scoring is not None:
        scorer = scoring

        @router.post(SCORE_PATH)
        def score_offer(request: Request, ref: str, force: str | None = None) -> JSONResponse:
            if request.headers.get(CLIENT_HEADER) != CLIENT_VALUE:
                return _failure("forbidden", FORBIDDEN_MESSAGE, HTTP_FORBIDDEN)
            parsed = parse_ref(ref)
            if parsed is None:
                return error_response(OfferInputInvalid("ref", _BAD_REF))
            forced = parse_flag(force)
            if forced is None:
                return error_response(OfferInputInvalid("force", _BAD_FLAG))
            return _score(service, scorer, parsed, force=forced)

    return router
