"""The Offer endpoints, behind the first-run gate (stories 2.10 and 2.4).

- ``POST /api/offers`` adds a manual Offer: 201 when created, 200 with the existing Offer when
  it duplicates one; ``data`` is ``{"created": bool, "offer": OfferDTO}``;
- ``GET /api/offers/{ref}`` reads one Offer by its UUID or its number, its full text included;
- ``GET /api/offers`` is the default queue: unscored Offers and those scored at or above the
  threshold, by Score, highest first, unscored last, leaving out any Offer that requires a
  language outside the working languages, but keeping every dream Offer whatever its Score or
  language; ``meta.hidden`` counts those left out. ``?all=true`` lists every Offer. The list
  items are :data:`OfferSummary`: an Offer without ``description``;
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
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    COST_CAP_EXCEEDED,
    CRITERIA_MISSING,
    HTTP_CONFLICT,
    HTTP_CREATED,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    HTTP_OK,
    HTTP_UNAVAILABLE,
    INVALID_INPUT,
    NO_CV_IMPORTED,
    STORE_UNAVAILABLE,
    Classified,
    ErrorTable,
    classify,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope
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
OFFER_NOT_FOUND: Final = "offer_not_found"
SCORING_FAILED: Final = "scoring_failed"
OFFER_FAILED_MESSAGE: Final = "the Offer could not be handled: check the app's output"
MAX_BODY_BYTES: Final = 1_000_000
"""Far above the largest valid body: 100 000 characters of text, at most 4 bytes each, fit."""
BAD_REF: Final = "an Offer is named by its number or its UUID"
MAX_DISPLAY_NO: Final = 2**63 - 1
MAX_DISPLAY_NO_DIGITS: Final = len(str(MAX_DISPLAY_NO))
"""The largest number SQLite can hold; a larger one names no Offer."""
_NOT_JSON: Final = "must be a JSON object"
BAD_FLAG: Final = "must be true or false"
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


class OfferListEnvelope(Envelope[list[OfferSummary]]):
    """The envelope of ``GET /api/offers``; ``meta.hidden`` counts the Offers left out."""


class OfferEnvelope(Envelope[OfferDTO]):
    """The envelope of ``GET /api/offers/{ref}`` and ``PUT /api/offers/{ref}/dream``."""


READ_ERRORS: Final = error_responses(HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
DREAM_ERRORS: Final = error_responses(HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
DREAM_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": DreamChoice.model_json_schema()}},
    }
}


# The error codes, by exception type; the first match wins.
ERRORS: Final[ErrorTable] = (
    (OfferInputInvalid, INVALID_INPUT, HTTP_INVALID),
    (OfferNotFound, OFFER_NOT_FOUND, HTTP_NOT_FOUND),
    (CriteriaMissing, CRITERIA_MISSING, HTTP_CONFLICT),
    (NoCvImported, NO_CV_IMPORTED, HTTP_CONFLICT),
    (StoreError, STORE_UNAVAILABLE, HTTP_ERROR),
)
FALLBACK: Final[Classified] = ("offer_failed", OFFER_FAILED_MESSAGE, HTTP_ERROR)
"""What an error :data:`ERRORS` does not name answers: no message leaked."""


def _listing(data: object, hidden: int) -> JSONResponse:
    return ok(data, meta={"hidden": hidden})


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope; a store or unexpected error leaks no message."""
    return failure(*classify(err, ERRORS, FALLBACK))


def _guarded(call: Callable[[], object], status: int = HTTP_OK) -> JSONResponse:
    try:
        data = call()
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(data, status=status)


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
        digits = value.lstrip("0") or "0"
        if len(digits) > MAX_DISPLAY_NO_DIGITS:  # bounded before int(): no digit-limit error
            return None
        number = int(digits)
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
    return ok(data, status=HTTP_CREATED if outcome.created else HTTP_OK)


def _score(
    service: OfferService, scoring: OfferScoringService, ref: UUID | int, *, force: bool
) -> JSONResponse:
    try:
        result, dto = scoring.score(service.get(ref), force=force)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    if result.status == "degraded":
        return failure(COST_CAP_EXCEEDED, result.reason or "", HTTP_UNAVAILABLE)
    if result.status == "failed":
        return failure(SCORING_FAILED, result.reason or "", HTTP_UNAVAILABLE)
    return ok({"status": result.status, "cache_hit": result.cache_hit, "offer": dto.to_json()})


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
        refusal = guard.refused(request, (CLIENT_VALUE,))
        if refusal is not None:
            return refusal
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
            return error_response(OfferInputInvalid("all", BAD_FLAG))
        return _listed(service, scoring, clock, include_all=include_all)

    @router.get(OFFER_PATH, response_model=OfferEnvelope, responses=READ_ERRORS)
    def get_offer(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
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
            return error_response(OfferInputInvalid("ref", BAD_REF))
        choice = parse_dream(await request.body())
        if choice is None:
            return failure(INVALID_INPUT, DREAM_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(
            _guarded,
            lambda: offer_json(service.set_dream(parsed, choice.is_dream), scoring, clock),
        )

    if scoring is not None:
        scorer = scoring

        @router.post(SCORE_PATH)
        def score_offer(request: Request, ref: str, force: str | None = None) -> JSONResponse:
            refusal = guard.refused(request, (CLIENT_VALUE,))
            if refusal is not None:
                return refusal
            parsed = parse_ref(ref)
            if parsed is None:
                return error_response(OfferInputInvalid("ref", BAD_REF))
            forced = parse_flag(force)
            if forced is None:
                return error_response(OfferInputInvalid("force", BAD_FLAG))
            return _score(service, scorer, parsed, force=forced)

    return router
