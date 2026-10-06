"""``Tu l'as envoyée ?`` (story 9.6): the Brief's re-read of the question, and what it records.

``GET /api/offers/{ref}/form/prefill/sent`` answers :class:`SentQuestionState`: the question
about the latest pre-fill (:class:`~propulse.domain.sent_question.SentQuestion`), or ``null``.
The Brief reads it again, at most every 5 seconds, only while that fill's handed-over window is
open or unknown; the companion's ``status`` is asked then, never in a background loop.

``POST /api/offers/{ref}/form/prefill/sent`` records what happened to the question: its body,
``{"fill_ref", "event"}``, names the fill and ``shown`` (the Brief showed it, once per opening)
or ``not_yet`` (Bruno's ``Pas encore``). It answers ``{"recorded": bool, "question"}``;
``recorded`` is ``false`` when the fill is not the one being asked about, or for a showing
while its window is not known closed. Both routes require ``X-ProPulse-Client: app`` or
``cli`` and refuse a cross-site request (:mod:`propulse.api.guard`).

Neither route marks anything: Bruno's ``Oui`` goes through the existing mark route (story
3.11), and nothing else reaches it. Errors use the Offer routes' codes (``invalid_input``,
``offer_not_found``, ``store_unavailable``, ``offer_failed``).
"""

from typing import Any, Final, Literal, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    INVALID_INPUT,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope
from propulse.api.offers import BAD_REF, error_response, parse_ref
from propulse.domain.driver import FillRef
from propulse.domain.sent_question import SentEvent, SentQuestion
from propulse.ports.errors import OfferInputInvalid

SENT_PATH: Final = "/api/offers/{ref}/form/prefill/sent"
MAX_SENT_BODY_BYTES: Final = 1024
SENT_BODY_MESSAGE: Final = "body: send exactly {fill_ref, event}, the event shown or not_yet"
SENT_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
SENT_ERRORS: Final = error_responses(HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)


class SentQuestionService(Protocol):
    """The question and its records; ``propulse.pipeline.sent_question.SentQuestions``."""

    def ask(self, ref: UUID | int) -> SentQuestion | None:
        """The question about the Offer ``ref``'s latest pre-fill, or ``None``."""
        ...

    def record(self, ref: UUID | int, fill_ref: str, event: SentEvent) -> bool:
        """Record that the question was shown, or Bruno's ``Pas encore``; whether it was."""
        ...


class SentBody(BaseModel):
    """The body of ``POST /api/offers/{ref}/form/prefill/sent``.

    Attributes:
        fill_ref: The fill the question is about.
        event: ``shown`` or ``not_yet``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fill_ref: FillRef
    event: Literal["shown", "not_yet"]
    """A :class:`~propulse.domain.sent_question.SentEvent`, inline: the body schema has no ref."""


SENT_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": SentBody.model_json_schema()}},
    }
}


class SentQuestionState(BaseModel):
    """What both routes answer.

    Attributes:
        question: The question about the latest pre-fill, or ``None``.
        recorded: Whether the ``POST`` appended a record (always ``false`` on the ``GET``).
    """

    question: SentQuestion | None = None
    recorded: bool = False


class SentQuestionEnvelope(Envelope[SentQuestionState]):
    """The envelope of ``/api/offers/{ref}/form/prefill/sent``."""


def parse_sent(raw: bytes) -> SentBody | None:
    """The body in ``raw``; ``None`` unless it is exactly ``{fill_ref, event}``."""
    if len(raw) > MAX_SENT_BODY_BYTES:
        return None
    try:
        return SentBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


def _ask(service: SentQuestionService, ref: UUID | int) -> JSONResponse:
    try:
        state = SentQuestionState(question=service.ask(ref))
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(state.model_dump(mode="json"))


def _record(service: SentQuestionService, ref: UUID | int, body: SentBody) -> JSONResponse:
    try:
        recorded = service.record(ref, body.fill_ref, SentEvent(body.event))
        state = SentQuestionState(question=service.ask(ref), recorded=recorded)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(state.model_dump(mode="json"))


def build_sent_question_router(service: SentQuestionService) -> APIRouter:
    """The question's routes around ``service``; the blocking calls run in the thread pool."""
    router = APIRouter()

    @router.get(SENT_PATH, response_model=SentQuestionEnvelope, responses=SENT_ERRORS)
    async def read_sent_question(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, SENT_CLIENTS)  # it may ask the companion: same guard
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
        return await run_in_threadpool(_ask, service, parsed)

    @router.post(
        SENT_PATH,
        response_model=SentQuestionEnvelope,
        responses=SENT_ERRORS,
        openapi_extra=SENT_BODY,
    )
    async def record_sent_question(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, SENT_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
        body = parse_sent(await request.body())
        if body is None:
            return failure(INVALID_INPUT, SENT_BODY_MESSAGE, HTTP_INVALID)
        return await run_in_threadpool(_record, service, parsed, body)

    return router
