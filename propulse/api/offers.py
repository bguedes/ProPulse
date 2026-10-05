"""The Offer endpoints, behind the first-run gate (stories 2.10 and 2.4).

- ``POST /api/offers`` adds a manual Offer: 201 when created, 200 with the existing Offer when
  it duplicates one; ``data`` is ``{"created": bool, "hydrated": bool, "offer": OfferDTO}``,
  ``hydrated`` being true when the duplicate held only a snippet and took the text (story 3.2);
- ``POST /api/offers/{ref}/hydrate`` takes ``{"text"?, "apply_url"?}`` and stores the pasted
  posting against the Offer, its hydration becoming ``pasted`` (story 3.2); ``data`` is
  :class:`HydratedOffer`. It calls no model and, with text, fetches nothing; the Offer is
  queued to be scored again. With blank or absent text and an apply URL, the posting is read
  from that URL through the careers readers and stored as ``driven`` (story 8.4c); a URL
  ProPulse may not read answers 422 ``apply_url_not_readable``, one on an undeclared
  host it could declare 422 ``apply_url_undeclared`` (story 8.6b: the Brief then asks
  for the entry it proposes, and nothing was sent to that host), a read that fails 422
  ``posting_unreadable``, and nothing is written. It requires ``X-ProPulse-Client: app`` or
  ``cli`` and a same-origin request;
- ``GET /api/offers/{ref}`` reads one Offer by its UUID or its number, its full text included,
  and its ``field_list`` (story 3.3): the fields the form behind its apply URL asks for, as the
  injected :class:`FieldListResolver` answers them (story 6.4: the observed list when a read of
  the form is stored, else the one anticipated from the URL string), each value filled from the
  confirmed CV by the injected :class:`FieldValues`; nothing is fetched, and no browser opens.
  The detail also carries ``form_readability`` (story 6.4): whether the form may be read on
  request (``POST .../form/read``, :mod:`propulse.api.form_reading`), else the closed reason.
  Every other answer carries the list with empty values, and the list items leave it out. The
  detail also carries ``job``,
  the Offer's latest generation job (``{job_id, status, result}``, story 3.7B), or ``null``
  without one, and ``answers`` (story 3.8): its open questions, each drafted answer merged with
  Bruno's edit (:class:`~propulse.domain.answers.AnswerView`), ``[]`` without an open question,
  ``null`` before any draft or edit or when the store cannot be read; every other answer
  carries ``null`` for both and the list items leave them out;
- ``PUT`` and ``DELETE /api/offers/{ref}/answers/{field}`` store and clear Bruno's edit of one
  drafted answer (story 3.8, see :mod:`propulse.api.answers`);
- ``GET /api/offers`` is the default queue: unscored Offers and those scored at or above the
  threshold, by Score, highest first, unscored last, leaving out any Offer that requires a
  language outside the working languages, but keeping every dream Offer whatever its Score or
  language; ``meta.hidden`` counts those left out. ``?all=true`` lists every Offer. The list
  items are :data:`OfferSummary`: an Offer without ``description``. Hidden Offers (quick fix
  QF-1) are in no list: ``meta.chrome_hidden`` counts them, ``?hidden=true`` lists them and
  ``POST .../unhide`` shows one again (:mod:`propulse.api.hidden_offers`);
- ``PUT /api/offers/{ref}/dream`` takes ``{"is_dream": bool}`` and answers the Offer (story
  2.6). It requires ``X-ProPulse-Client: app`` or ``cli`` and refuses a ``Sec-Fetch-Site`` other
  than ``same-origin`` (see :mod:`propulse.api.guard`); a change is recorded as
  ``offer.dream_changed``, by Bruno;
- ``POST /api/offers/{ref}/score`` scores one Offer now; ``?force=true`` calls the model even
  for inputs already scored. ``data`` is ``{"status", "cache_hit", "offer": OfferDTO}``, ``status``
  ``skipped`` (no model call) for an Offer with too little text to score (quick fix QF-2);
- ``POST /api/offers/{ref}/posting-match/confirm`` and ``.../reject`` take ``{"read_id"}``, the
  found posting Bruno saw (story 8.4b), with the dream route's guard. Confirm stores the read's
  text and apply URL on the Offer as ``driven`` and answers :class:`HydratedOffer`; reject
  records the rejection, reads the next candidates when needed, and answers the Offer as now
  shown. Both refuse with 409 ``posting_match_changed`` when that read is no longer the
  proposal and 409 ``offer_already_hydrated`` when the Offer is no longer ``snippet_only``.

With a :class:`PostingMatchService`, a ``snippet_only`` Offer with a found posting is answered
``fetched`` by the list and the detail, and the detail carries it as ``posting_match``
(``null`` otherwise). ``fetched`` is derived on every read; no ``GET`` ever fetches anything.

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
from typing import Any, Final
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, ValidationError

from propulse.api import guard
from propulse.api.answers import add_answer_routes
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
    report_failure,
)
from propulse.api.envelope import Envelope
from propulse.api.hidden_offers import (
    CHROME_HIDDEN_META,
    HiddenOfferService,
    add_hidden_routes,
    chrome_hidden,
    hidden_listing,
)
from propulse.api.offer_services import (
    AnswerViews,
    FieldListResolver,
    FieldValues,
    LatestJobs,
    OfferScoringService,
    OfferService,
    PostingMatchService,
    PrefillStateReader,
)
from propulse.domain.answers import AnswerView
from propulse.domain.jobs import OfferJob
from propulse.domain.offers import (
    FETCHED,
    Hydration,
    Offer,
    OfferDTO,
    OfferSummary,
    PostingMatch,
)
from propulse.domain.scoring import describe
from propulse.pipeline.field_lists import ResolvedList
from propulse.ports.errors import (
    ApplyUrlNotReadable,
    ApplyUrlUndeclared,
    CriteriaMissing,
    NoCvImported,
    OfferAlreadyHydrated,
    OfferHidden,
    OfferInputInvalid,
    OfferIsDigestChrome,
    OfferNotFound,
    PostingMatchChanged,
    PostingUnreadable,
    StoreError,
)

OFFERS_PATH: Final = "/api/offers"
OFFER_PATH: Final = "/api/offers/{ref}"
SCORE_PATH: Final = "/api/offers/{ref}/score"
DREAM_PATH: Final = "/api/offers/{ref}/dream"
HYDRATE_PATH: Final = "/api/offers/{ref}/hydrate"
CONFIRM_MATCH_PATH: Final = "/api/offers/{ref}/posting-match/confirm"
REJECT_MATCH_PATH: Final = "/api/offers/{ref}/posting-match/reject"
POSTING_MATCH_CHANGED: Final = "posting_match_changed"
APPLY_URL_NOT_READABLE: Final = "apply_url_not_readable"
APPLY_URL_UNDECLARED: Final = "apply_url_undeclared"
POSTING_UNREADABLE: Final = "posting_unreadable"
OFFER_ALREADY_HYDRATED: Final = "offer_already_hydrated"
OFFER_HIDDEN: Final = "offer_hidden"
OFFER_IS_DIGEST_CHROME: Final = "offer_is_digest_chrome"
MATCH_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
DREAM_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
HYDRATE_CLIENTS: Final = DREAM_CLIENTS
DREAM_BODY_MESSAGE: Final = 'the body must be exactly {"is_dream": true | false}'
MAX_DREAM_BODY_BYTES: Final = 1_000
OFFER_NOT_FOUND: Final = "offer_not_found"
SCORING_FAILED: Final = "scoring_failed"
LATEST_JOB_FAILED: Final = "latest_job_failed"
ANSWERS_FAILED: Final = "answers_failed"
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


class ManualOfferBody(BaseModel):
    """The body of ``POST /api/offers``; limits are checked by the service."""

    model_config = ConfigDict(extra="forbid")

    url: StrictStr
    title: StrictStr
    company: StrictStr
    location: StrictStr | None = None
    text: StrictStr = Field(repr=False)


class HydrateBody(BaseModel):
    """The body of ``POST /api/offers/{ref}/hydrate``; limits are checked by the service."""

    model_config = ConfigDict(extra="forbid")

    text: StrictStr | None = Field(default=None, repr=False)
    apply_url: StrictStr | None = None


class MatchBody(BaseModel):
    """The body of the two ``posting-match`` routes: the read Bruno saw."""

    model_config = ConfigDict(extra="forbid")

    read_id: UUID


class HydratedOffer(BaseModel):
    """What ``POST /api/offers/{ref}/hydrate`` answers.

    Attributes:
        previous_hydration: The Offer's hydration before.
        application_created: Whether this first hydration created its Application.
        offer: The Offer as now stored.
    """

    previous_hydration: Hydration
    application_created: bool
    offer: OfferDTO


class DreamChoice(BaseModel):
    """The body of ``PUT /api/offers/{ref}/dream``."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    is_dream: StrictBool


class OfferListEnvelope(Envelope[list[OfferSummary]]):
    """The envelope of ``GET /api/offers``; ``meta.hidden`` counts the Offers left out."""


class OfferEnvelope(Envelope[OfferDTO]):
    """The envelope of ``GET /api/offers/{ref}`` and ``PUT /api/offers/{ref}/dream``."""


class HydratedEnvelope(Envelope[HydratedOffer]):
    """The envelope of ``POST /api/offers/{ref}/hydrate``."""


READ_ERRORS: Final = error_responses(HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
DREAM_ERRORS: Final = error_responses(HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
DREAM_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": DreamChoice.model_json_schema()}},
    }
}
MATCH_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)
MATCH_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": MatchBody.model_json_schema()}},
    }
}
HYDRATE_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": HydrateBody.model_json_schema()}},
    }
}


# The error codes, by exception type; the first match wins.
ERRORS: Final[ErrorTable] = (
    (OfferInputInvalid, INVALID_INPUT, HTTP_INVALID),
    (OfferIsDigestChrome, OFFER_IS_DIGEST_CHROME, HTTP_INVALID),
    (OfferHidden, OFFER_HIDDEN, HTTP_CONFLICT),
    (ApplyUrlUndeclared, APPLY_URL_UNDECLARED, HTTP_INVALID),
    (ApplyUrlNotReadable, APPLY_URL_NOT_READABLE, HTTP_INVALID),
    (PostingUnreadable, POSTING_UNREADABLE, HTTP_INVALID),
    (OfferNotFound, OFFER_NOT_FOUND, HTTP_NOT_FOUND),
    (PostingMatchChanged, POSTING_MATCH_CHANGED, HTTP_CONFLICT),
    (OfferAlreadyHydrated, OFFER_ALREADY_HYDRATED, HTTP_CONFLICT),
    (CriteriaMissing, CRITERIA_MISSING, HTTP_CONFLICT),
    (NoCvImported, NO_CV_IMPORTED, HTTP_CONFLICT),
    (StoreError, STORE_UNAVAILABLE, HTTP_ERROR),
)
FALLBACK: Final[Classified] = ("offer_failed", OFFER_FAILED_MESSAGE, HTTP_ERROR)
"""What an error :data:`ERRORS` does not name answers: no message leaked."""


def _listing(data: object, hidden: int, chrome: int) -> JSONResponse:
    return ok(data, meta={"hidden": hidden, CHROME_HIDDEN_META: chrome})


def _guarded_listing(call: Callable[[], list[dict[str, Any]]]) -> JSONResponse:
    try:
        return _listing(call(), 0, 0)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)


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


def _dto(offer: Offer, scoring: OfferScoringService | None, clock: Clock) -> OfferDTO:
    return describe(offer, now=clock()) if scoring is None else scoring.describe(offer)


def offer_json(
    offer: Offer, scoring: OfferScoringService | None = None, clock: Clock = _system_clock
) -> dict[str, Any]:
    """The API form of ``offer``: its DTO, unset server-computed fields omitted.

    Without ``scoring``, the DTO is unscored, its age computed against ``clock``.
    """
    return _dto(offer, scoring, clock).to_json()


def _latest_job(jobs: LatestJobs, offer_id: UUID) -> OfferJob | None:
    """The Offer's latest job; ``None`` when the jobs store cannot be read, recorded by type."""
    try:
        return jobs.latest_for_offer(offer_id)
    except StoreError as err:
        report_failure(LATEST_JOB_FAILED, err)
        return None


def _answers(
    answers: AnswerViews, offer: Offer, resolved: ResolvedList | None
) -> tuple[AnswerView, ...] | None:
    """The Offer's merged answers; ``None`` when they cannot be read, recorded by type."""
    try:
        return answers.views(offer, resolved)
    except Exception as err:  # the detail must still answer; nothing leaks but the type
        report_failure(ANSWERS_FAILED, err)
        return None


def detail_json(
    offer: Offer,
    scoring: OfferScoringService | None,
    clock: Clock,
    values: FieldValues | None,
    jobs: LatestJobs | None = None,
    answers: AnswerViews | None = None,
    matches: PostingMatchService | None = None,
    lists: FieldListResolver | None = None,
    prefills: PrefillStateReader | None = None,
) -> dict[str, Any]:
    """:func:`offer_json`, filled for the detail read.

    Its field list is the one ``lists`` resolves, when given (else the DTO's anticipated one), its
    values come from ``values``, its latest generation job from ``jobs``, its
    merged answers from ``answers`` and its found posting from ``matches``, each when given;
    without one, or when its store cannot be read, ``job`` or ``answers`` is ``null``.
    Its pre-fill readiness and latest outcome come from ``prefills`` (story 6.5), when it and
    ``lists`` are given; without the resolver, readiness is not reported.
    """
    dto = _dto(offer, scoring, clock)
    if matches is not None:
        dto = with_match(dto, matches.proposal(offer))
    resolved = None if lists is None else lists.resolve(offer)  # once per request
    if resolved is not None:
        dto = dto.model_copy(update={"field_list": resolved.target})
    if values is not None:
        dto = dto.model_copy(update={"field_list": values.fill(offer.id, dto.field_list)})
    if jobs is not None:
        dto = dto.model_copy(update={"job": _latest_job(jobs, offer.id)})
    if answers is not None:
        dto = dto.model_copy(update={"answers": _answers(answers, offer, resolved)})
    if prefills is not None and resolved is not None:  # never "not read" from a guessed list
        state = prefills.state(offer, resolved.target)
        dto = dto.model_copy(
            update={"prefill_readiness": state.readiness, "latest_prefill": state.latest}
        )
    return dto.to_json()


def with_match(dto: OfferDTO, match: PostingMatch | None) -> OfferDTO:
    """``dto`` answered ``fetched`` with its found posting, when it has one; else as it is."""
    if match is None:
        return dto
    return dto.model_copy(update={"hydration": FETCHED, "posting_match": match})


def _fetched(dtos: list[OfferDTO], matches: PostingMatchService | None) -> list[OfferDTO]:
    """``dtos`` with each ``fetched`` one answered so; the list carries no ``posting_match``."""
    if matches is None:
        return dtos
    fetched = matches.fetched_ids(dtos)
    return [
        dto.model_copy(update={"hydration": FETCHED}) if dto.id in fetched else dto for dto in dtos
    ]


def _listed(
    service: OfferService,
    scoring: OfferScoringService | None,
    clock: Clock,
    matches: PostingMatchService | None,
    *,
    include_all: bool,
    hidden_offers: HiddenOfferService | None = None,
) -> JSONResponse:
    try:
        chrome = chrome_hidden(hidden_offers)
        if scoring is None:
            now = clock()
            offers, hidden = [describe(offer, now=now) for offer in service.list()], 0
        else:
            offers, hidden = scoring.queue(include_all=include_all)
        shown = _fetched(offers, matches)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return _listing([dto.to_summary_json() for dto in shown], hidden, chrome)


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
    reasons = {
        "extra_forbidden": "is not allowed",
        "missing": "is required",
        "uuid_parsing": "must be a UUID",
        "uuid_type": "must be a UUID",
    }
    return OfferInputInvalid(str(location[0]), reasons.get(kind, "must be a string"))


def _add(
    service: OfferService,
    scoring: OfferScoringService | None,
    clock: Clock,
    body: ManualOfferBody,
) -> JSONResponse:
    try:
        outcome = service.add(
            url=body.url,
            title=body.title,
            company=body.company,
            location=body.location,
            text=body.text,
        )
        offer = offer_json(outcome.offer, scoring, clock)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    data = {"created": outcome.created, "hydrated": outcome.hydrated, "offer": offer}
    return ok(data, status=HTTP_CREATED if outcome.created else HTTP_OK)


def _hydrate(
    service: OfferService,
    scoring: OfferScoringService | None,
    clock: Clock,
    ref: UUID | int,
    body: HydrateBody,
) -> JSONResponse:
    try:
        outcome = service.hydrate(ref, text=body.text, apply_url=body.apply_url)
        offer = offer_json(outcome.offer, scoring, clock)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(
        {
            "previous_hydration": outcome.previous,
            "application_created": outcome.application_created,
            "offer": offer,
        }
    )


def _confirm(
    matches: PostingMatchService,
    detail: Callable[[Offer], dict[str, Any]],
    ref: UUID | int,
    read_id: UUID,
) -> JSONResponse:
    try:
        outcome = matches.confirm(ref, read_id)
        offer = detail(outcome.offer)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(
        {
            "previous_hydration": outcome.previous,
            "application_created": outcome.application_created,
            "offer": offer,
        }
    )


def _reject(
    matches: PostingMatchService,
    service: OfferService,
    detail: Callable[[Offer], dict[str, Any]],
    ref: UUID | int,
    read_id: UUID,
) -> JSONResponse:
    try:
        matches.reject(ref, read_id)
        offer = detail(service.get(ref))
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(offer)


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
    field_values: FieldValues | None = None,
    jobs: LatestJobs | None = None,
    answers: AnswerViews | None = None,
    matches: PostingMatchService | None = None,
    hidden: HiddenOfferService | None = None,
    field_lists: FieldListResolver | None = None,
    prefill_states: PrefillStateReader | None = None,
) -> APIRouter:
    """Build the Offer routes around ``service``.

    Args:
        service: The injected Offer service.
        scoring: The injected scoring service; without it, Offers are listed unscored and
            newest first, and the score route is absent.
        clock: The current UTC time, for the age of an unscored listing (without ``scoring``).
        field_values: Fills the detail's field list from the confirmed CV; without it, every
            value is empty.
        jobs: Reads the detail's latest generation job (story 3.7B); without it, ``job`` is
            ``null``.
        answers: Reads the detail's merged answers and stores Bruno's edits (story 3.8);
            without it, ``answers`` is ``null`` and the edit routes are absent.
        matches: Derives the found postings and records Bruno's answer (story 8.4b); without
            it, every Offer keeps its stored hydration and the ``posting-match`` routes are
            absent.
        hidden: The hidden Offers (quick fix QF-1); without it, ``?hidden=true`` lists none,
            ``meta.chrome_hidden`` is 0 and the unhide route is absent.
        field_lists: Resolves the detail's field list (story 6.4); without it, the DTO's
            anticipated list is shown.
        prefill_states: Reads the detail's pre-fill readiness and latest outcome (story
            6.5); without it, both are ``null``.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    hidden_service = hidden

    def detail(offer: Offer) -> dict[str, Any]:
        return detail_json(
            offer,
            scoring,
            clock,
            field_values,
            jobs,
            answers,
            matches,
            field_lists,
            prefill_states,
        )

    def describe_offer(offer: Offer) -> OfferDTO:
        return _dto(offer, scoring, clock)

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
        return await run_in_threadpool(_add, service, scoring, clock, body)

    @router.get(OFFERS_PATH, response_model=OfferListEnvelope, responses=READ_ERRORS)
    def list_offers(all: str | None = None, hidden: str | None = None) -> JSONResponse:
        include_all, only_hidden = parse_flag(all), parse_flag(hidden)
        if include_all is None or only_hidden is None:
            return error_response(
                OfferInputInvalid("all" if include_all is None else "hidden", BAD_FLAG)
            )
        if only_hidden:
            return _guarded_listing(lambda: hidden_listing(hidden_service, describe_offer))
        return _listed(
            service, scoring, clock, matches, include_all=include_all, hidden_offers=hidden_service
        )

    @router.get(OFFER_PATH, response_model=OfferEnvelope, responses=READ_ERRORS)
    def get_offer(ref: str) -> JSONResponse:
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
        return _guarded(lambda: detail(service.get(parsed)))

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

    @router.post(
        HYDRATE_PATH,
        response_model=HydratedEnvelope,
        responses=DREAM_ERRORS,
        openapi_extra=HYDRATE_BODY,
    )
    async def hydrate(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, HYDRATE_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return error_response(OfferInputInvalid("body", "is too large"))
        try:
            body = HydrateBody.model_validate_json(raw)
        except ValidationError as err:  # the input is never echoed back
            return error_response(_invalid_body(err))
        return await run_in_threadpool(_hydrate, service, scoring, clock, parsed, body)

    if answers is not None:
        add_answer_routes(router, answers, parse_ref)

    if hidden_service is not None:
        add_hidden_routes(
            router,
            hidden_service,
            parse_ref=parse_ref,
            fail=error_response,
            describe=describe_offer,
            envelope=OfferEnvelope,
        )

    if matches is not None:
        _add_match_routes(router, matches, service, detail)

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


async def _match_request(request: Request, ref: str) -> tuple[UUID | int, UUID] | JSONResponse:
    """The Offer and the read a ``posting-match`` request names, or its refusal."""
    refusal = guard.refused(request, MATCH_CLIENTS)
    if refusal is not None:
        return refusal
    parsed = parse_ref(ref)
    if parsed is None:
        return error_response(OfferInputInvalid("ref", BAD_REF))
    raw = await request.body()
    if len(raw) > MAX_DREAM_BODY_BYTES:
        return error_response(OfferInputInvalid("body", "is too large"))
    try:
        body = MatchBody.model_validate_json(raw)
    except ValidationError as err:  # the input is never echoed back
        return error_response(_invalid_body(err))
    return parsed, body.read_id


def _add_match_routes(
    router: APIRouter,
    matches: PostingMatchService,
    service: OfferService,
    detail: Callable[[Offer], dict[str, Any]],
) -> None:
    """Add the confirm and reject routes of a found posting (story 8.4b)."""

    @router.post(
        CONFIRM_MATCH_PATH,
        response_model=HydratedEnvelope,
        responses=MATCH_ERRORS,
        openapi_extra=MATCH_BODY,
    )
    async def confirm_match(request: Request, ref: str) -> JSONResponse:
        named = await _match_request(request, ref)
        if isinstance(named, JSONResponse):
            return named
        return await run_in_threadpool(_confirm, matches, detail, *named)

    @router.post(
        REJECT_MATCH_PATH,
        response_model=OfferEnvelope,
        responses=MATCH_ERRORS,
        openapi_extra=MATCH_BODY,
    )
    async def reject_match(request: Request, ref: str) -> JSONResponse:
        named = await _match_request(request, ref)
        if isinstance(named, JSONResponse):
            return named
        return await run_in_threadpool(_reject, matches, service, detail, *named)
