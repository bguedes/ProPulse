"""Bruno's edits of the drafted answers (story 3.8), mounted beside the Offer routes.

- ``PUT /api/offers/{ref}/answers/{field}`` takes ``{"text"}`` (not blank, at most 20 000
  characters) and stores it as Bruno's answer to the open question ``field`` (its label,
  URL-encoded), over his earlier one; ``data`` is the field's :class:`AnswerView`, the edit
  merged over the draft;
- ``DELETE`` on the same path removes his answer, so the draft shows again; any field holding an
  edit may be cleared, one no longer asked included; ``data`` is the field's view too.

Both require ``X-ProPulse-Client: app`` and a same-origin request (see
:mod:`propulse.api.guard`), call no model, and are recorded by Bruno, with the field's index
and the text's length only. Errors use the ``{ok, data, error, meta}`` envelope:
``invalid_input`` (422: a malformed ``ref`` or body, a text over the limit),
``offer_not_found`` (404), ``answer_field_not_found`` (404: ``field`` is not one of the Offer's
current open questions), ``offer_not_hydrated`` (409: the Offer has no Application yet),
``store_unavailable`` (500), and, for anything unexpected, ``offer_failed`` (500) with no
message leaked.
"""

from collections.abc import Callable
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    INVALID_INPUT,
    STORE_UNAVAILABLE,
    Classified,
    ErrorTable,
    classify,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope
from propulse.domain.answers import MAX_EDIT_LENGTH, AnswerView
from propulse.ports.errors import (
    AnswerFieldNotFound,
    OfferInputInvalid,
    OfferNotFound,
    OfferNotHydrated,
    StoreError,
)

ANSWER_PATH: Final = "/api/offers/{ref}/answers/{field:path}"
"""``field`` is a label, which may hold a ``/`` (``Cover letter / motivation``)."""
ANSWER_CLIENTS: Final = (APP_CLIENT_VALUE,)
MAX_ANSWER_BODY_BYTES: Final = 200_000
"""Far above the largest valid body: 20 000 characters, each at most a 6-byte JSON escape."""
ANSWER_BODY_MESSAGE: Final = (
    f'the body must be exactly {{"text": "..."}}, not blank, at most {MAX_EDIT_LENGTH} characters'
)
ANSWER_FIELD_NOT_FOUND: Final = "answer_field_not_found"
OFFER_NOT_HYDRATED: Final = "offer_not_hydrated"
OFFER_FAILED_MESSAGE: Final = "the Offer could not be handled: check the app's output"

ERRORS: Final[ErrorTable] = (
    (OfferInputInvalid, INVALID_INPUT, HTTP_INVALID),
    (OfferNotFound, "offer_not_found", HTTP_NOT_FOUND),
    (AnswerFieldNotFound, ANSWER_FIELD_NOT_FOUND, HTTP_NOT_FOUND),
    (OfferNotHydrated, OFFER_NOT_HYDRATED, HTTP_CONFLICT),
    (StoreError, STORE_UNAVAILABLE, HTTP_ERROR),
)
FALLBACK: Final[Classified] = ("offer_failed", OFFER_FAILED_MESSAGE, HTTP_ERROR)


class AnswerEdits(Protocol):
    """Bruno's edits; ``propulse.pipeline.answer_book.AnswerBook`` has them."""

    def edit(self, ref: UUID | int, field: str, text: str) -> AnswerView:
        """Store ``text`` as his answer to ``field``; answer the field's view."""
        ...

    def clear(self, ref: UUID | int, field: str) -> AnswerView:
        """Remove his answer to ``field``; answer the field's view."""
        ...


class AnswerEditBody(BaseModel):
    """The body of ``PUT /api/offers/{ref}/answers/{field}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: StrictStr = Field(max_length=MAX_EDIT_LENGTH, repr=False)


class AnswerEnvelope(Envelope[AnswerView]):
    """The envelope of ``PUT`` and ``DELETE /api/offers/{ref}/answers/{field}``."""


ANSWER_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)
ANSWER_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": AnswerEditBody.model_json_schema()}},
    }
}


def parse_answer(raw: bytes) -> AnswerEditBody | None:
    """The body in ``raw``; ``None`` unless it is exactly ``{text}``, not blank, in the limit."""
    if len(raw) > MAX_ANSWER_BODY_BYTES:
        return None
    try:
        body = AnswerEditBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None
    return body if body.text.strip() else None


type ParseRef = Callable[[str], UUID | int | None]


def _answered(call: Callable[[], AnswerView]) -> JSONResponse:
    try:
        view = call()
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify(err, ERRORS, FALLBACK))
    return ok(view.model_dump(mode="json"))


def add_answer_routes(router: APIRouter, answers: AnswerEdits, parse_ref: ParseRef) -> None:
    """Mount the edit routes on ``router``.

    Args:
        router: The Offer router.
        answers: Bruno's edits.
        parse_ref: ``propulse.api.offers.parse_ref``: an Offer's number or UUID, else ``None``.
    """
    bad_ref = OfferInputInvalid("ref", "an Offer is named by its number or its UUID")

    @router.put(
        ANSWER_PATH,
        response_model=AnswerEnvelope,
        responses=ANSWER_ERRORS,
        openapi_extra=ANSWER_BODY,
    )
    async def edit_answer(request: Request, ref: str, field: str) -> JSONResponse:
        refusal = guard.refused(request, ANSWER_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify(bad_ref, ERRORS, FALLBACK))
        body = parse_answer(await request.body())
        if body is None:
            return failure(INVALID_INPUT, ANSWER_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(_answered, lambda: answers.edit(parsed, field, body.text))

    @router.delete(ANSWER_PATH, response_model=AnswerEnvelope, responses=ANSWER_ERRORS)
    async def clear_answer(request: Request, ref: str, field: str) -> JSONResponse:
        refusal = guard.refused(request, ANSWER_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify(bad_ref, ERRORS, FALLBACK))
        return await run_in_threadpool(_answered, lambda: answers.clear(parsed, field))
