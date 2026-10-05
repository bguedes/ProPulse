"""The generation job endpoints (story 3.7), behind the first-run gate.

- ``POST /api/offers/{ref}/generate`` checks the preconditions, then answers ``202`` at once
  with ``{"job_id", "created", "display_no", "force_ignored"}``: a new job, or (``created:
  false``) the one already in flight for the Offer, queued again should the worker have lost it.
  ``?force=true`` calls the models even for inputs already generated; ``force_ignored`` is true
  when it was asked but the job joined is not forced. ``?scope=answers`` (story 9.2) starts a
  job that redoes only the answers, against the stored adaptation (``scope=full``, the
  default, redoes the CV and the answers); it is never forced (``force=true`` with it answers
  422), it answers ``409 not_adapted`` without a stored adaptation, and a job of either scope
  already in flight is answered, its ``scope`` in the reply. It calls a model through the worker,
  so it is refused while the gate is red like ``/adapt``; it requires ``X-ProPulse-Client:
  app`` or ``cli`` and refuses a ``Sec-Fetch-Site`` other than ``same-origin``. A missing
  precondition answers today's 409 codes (``offer_not_hydrated``, ``offer_not_scored``,
  ``no_cv_imported``) and no job exists;
- ``GET /api/jobs/{id}`` answers the job and every event it has, read in one transaction, with
  the Offer's package page;
- ``GET /api/jobs/{id}/events`` streams the job's events as server-sent events
  (``text/event-stream``). It opens with ``retry: 3000``; then each event is one message whose
  ``id:`` is the event's ``seq`` and whose ``data:`` is the event as JSON. The stream replays
  every event after ``Last-Event-ID`` (or all of them), then polls the store every
  :data:`POLL_S` seconds, sends a comment heartbeat every :data:`HEARTBEAT_S` seconds without
  an event, and after the job's final event sends ``event: end`` (``data: {}``) and closes, so
  an ``EventSource`` stops reconnecting; a finished job replayed with nothing left gets that end
  too. It stops as soon as the client disconnects. It is a view over stored state: a reconnect
  loses nothing, and it lists what the snapshot lists, in the same order.

An unknown or malformed job id answers 404 ``job_not_found``. Errors use the envelope, with the
codes of :mod:`propulse.api.package` and :mod:`propulse.api.offers` for the start. The work is
done by a :class:`JobService` the composition root injects.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    HTTP_OK,
    INVALID_INPUT,
    NO_STORE,
    error_responses,
    failure,
    ok,
    report_failure,
)
from propulse.api.envelope import Envelope
from propulse.api.offers import BAD_FLAG, BAD_REF, parse_flag, parse_ref
from propulse.api.package import classify_error, page_url
from propulse.domain.jobs import (
    Job,
    JobEvent,
    JobResult,
    JobScope,
    JobSnapshot,
    JobStarted,
    JobStatus,
    JobSummary,
)
from propulse.ports.errors import JobNotFound, OfferInputInvalid

GENERATE_PATH: Final = "/api/offers/{ref}/generate"
JOB_PATH: Final = "/api/jobs/{job_id}"
EVENTS_PATH: Final = "/api/jobs/{job_id}/events"
GENERATE_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
HTTP_ACCEPTED: Final = 202
JOB_NOT_FOUND: Final = "job_not_found"
JOB_NOT_FOUND_MESSAGE: Final = "no generation job has this id"
STREAM_FAILED: Final = "job_stream_failed"
LAST_EVENT_ID: Final = "Last-Event-ID"
BAD_LAST_EVENT_ID: Final = "must be the seq of an event: a whole number, 0 or more"
EVENT_STREAM: Final = "text/event-stream"
POLL_S: Final = 0.5
HEARTBEAT_S: Final = 15.0
HEARTBEAT: Final = ": heartbeat\n\n"
RETRY: Final = "retry: 3000\n\n"
END: Final = "event: end\ndata: {}\n\n"
STREAM_HEADERS: Final = {**NO_STORE, "X-Accel-Buffering": "no"}
MAX_SEQ_DIGITS: Final = 18
SCOPES: Final[dict[str, JobScope]] = {"full": "full", "answers": "answers"}
BAD_SCOPE: Final = "must be full or answers"


class JobService(Protocol):
    """What the endpoints need; ``propulse.pipeline.generation.GenerationService`` has it."""

    def start(
        self, ref: UUID | int, *, force: bool = False, scope: JobScope = "full"
    ) -> JobStarted:
        """Start a job of ``scope`` for the Offer ``ref``, or answer the one in flight."""
        ...

    def snapshot(self, job_id: UUID) -> JobSnapshot:
        """The job and every event it has, read at one moment."""
        ...

    def job(self, job_id: UUID) -> Job:
        """The job."""
        ...

    def events_after(self, job_id: UUID, seq: int) -> tuple[JobEvent, ...]:
        """The job's events numbered above ``seq``, in order."""
        ...


class JobView(BaseModel):
    """A job as ``GET /api/jobs/{id}`` answers it: its fields, its page and its events.

    Attributes:
        job_id: The job's id.
        offer_id: The Offer it generates for.
        display_no: That Offer's number.
        url: The Offer's package page.
        status: ``queued``, ``running`` or ``finished``.
        result: How it ended, once finished: ``ok``, ``degraded`` or ``failed``.
        reason: Why it is not ``ok``, once finished.
        force: Whether it was asked to call the models even for inputs already generated.
        scope: ``full`` (the CV, then the answers) or ``answers`` (the answers only).
        summary: The last stage's counts, once finished.
        created_at: When it was created.
        finished_at: When it finished.
        events: Every event it has, by ``seq``.
    """

    job_id: UUID
    offer_id: UUID
    display_no: int
    url: str
    status: JobStatus
    result: JobResult | None
    reason: str | None
    force: bool
    scope: JobScope
    summary: JobSummary
    created_at: str
    finished_at: str | None
    events: list[JobEvent]


class JobStartedEnvelope(Envelope[JobStarted]):
    """The envelope of ``POST /api/offers/{ref}/generate``."""


class JobEnvelope(Envelope[JobView]):
    """The envelope of ``GET /api/jobs/{id}``."""


GENERATE_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)
READ_ERRORS: Final = error_responses(HTTP_NOT_FOUND, HTTP_INVALID, HTTP_ERROR)
STREAM_CONTENT: Final[dict[str, Any]] = {
    "description": (
        "Server-sent events. First `retry: 3000`; then one message per job event, `id:` its "
        "seq and `data:` the event as one line of JobEvent JSON; `: heartbeat` comments while "
        "quiet; after the job's final event, `event: end` with `data: {}`, then the stream "
        "closes."
    ),
    "content": {EVENT_STREAM: {"schema": {"type": "string"}}},
}


def job_view(snapshot: JobSnapshot) -> JobView:
    """The API form of ``snapshot``."""
    job = snapshot.job
    return JobView(
        job_id=job.id,
        offer_id=job.offer_id,
        display_no=job.display_no,
        url=page_url(job.display_no),
        status=job.status,
        result=job.result,
        reason=job.reason,
        force=job.force,
        scope=job.scope,
        summary=job.summary,
        created_at=job.created_at,
        finished_at=job.finished_at,
        events=list(snapshot.events),
    )


def sse_message(event: JobEvent) -> str:
    """One server-sent event: ``id:`` its ``seq``, ``data:`` the event as one JSON line."""
    return f"id: {event.seq}\ndata: {event.model_dump_json()}\n\n"


def parse_job_id(value: str) -> UUID | None:
    """A job id, or ``None`` when ``value`` is not a UUID."""
    try:
        return UUID(value)
    except ValueError:
        return None


def parse_last_event_id(value: str | None) -> int | None:
    """The ``Last-Event-ID`` header as a seq: 0 when absent; ``None`` when malformed."""
    if value is None or not value.strip():
        return 0
    text = value.strip()
    if not (text.isascii() and text.isdigit()) or len(text) > MAX_SEQ_DIGITS:
        return None
    return int(text)


def _not_found() -> JSONResponse:
    return failure(JOB_NOT_FOUND, JOB_NOT_FOUND_MESSAGE, HTTP_NOT_FOUND)


def _error(err: Exception) -> JSONResponse:
    if isinstance(err, JobNotFound):
        return _not_found()
    return failure(*classify_error(err))


def _start(service: JobService, ref: UUID | int, *, force: bool, scope: JobScope) -> JSONResponse:
    try:
        started = service.start(ref, force=force, scope=scope)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    return ok(started.model_dump(mode="json"), status=HTTP_ACCEPTED)


def _snapshot(service: JobService, job_id: UUID) -> JSONResponse:
    try:
        view = job_view(service.snapshot(job_id))
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return _error(err)
    return ok(view.model_dump(mode="json"))


class Disconnected(Protocol):
    """What the stream asks of its request: whether the client went away."""

    async def is_disconnected(self) -> bool:
        """Whether the client disconnected."""
        ...


async def event_stream(
    service: JobService,
    job_id: UUID,
    after: int,
    *,
    poll_s: float,
    heartbeat_s: float,
    request: Disconnected,
) -> AsyncIterator[str]:
    """``retry:``, the job's events after ``after``, each new one, then ``event: end``.

    The job's status is read before its events: the final event commits with the ``finished``
    status, so once the status reads ``finished`` the events read next hold the final one. A
    store failure ends the stream, recorded by type only; a reconnect resumes it. A client that
    disconnected ends it at the next loop.
    """
    yield RETRY
    last = after
    quiet = 0.0
    while True:
        if await request.is_disconnected():
            return
        try:
            job = await run_in_threadpool(service.job, job_id)
            events = await run_in_threadpool(service.events_after, job_id, last)
        except Exception as err:  # the stream ends; the client reconnects from its last id
            report_failure(STREAM_FAILED, err)
            return
        for event in events:
            yield sse_message(event)
            last = event.seq
        if job.status is JobStatus.FINISHED:
            yield END
            return
        quiet = 0.0 if events else quiet + poll_s
        if quiet >= heartbeat_s:
            yield HEARTBEAT
            quiet = 0.0
        await asyncio.sleep(poll_s)


def build_jobs_router(
    service: JobService, *, poll_s: float | None = None, heartbeat_s: float | None = None
) -> APIRouter:
    """Build the job routes around ``service``.

    Args:
        service: The injected job service.
        poll_s: How often the stream reads the store, in seconds; :data:`POLL_S` by default.
        heartbeat_s: How long the stream stays quiet before a heartbeat, in seconds;
            :data:`HEARTBEAT_S` by default.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()
    poll = POLL_S if poll_s is None else poll_s
    heartbeat = HEARTBEAT_S if heartbeat_s is None else heartbeat_s

    @router.post(
        GENERATE_PATH,
        response_model=JobStartedEnvelope,
        status_code=HTTP_ACCEPTED,
        responses=GENERATE_ERRORS,
    )
    def generate(
        request: Request, ref: str, force: str | None = None, scope: str | None = None
    ) -> JSONResponse:
        refusal = guard.refused(request, GENERATE_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return _error(OfferInputInvalid("ref", BAD_REF))
        forced = parse_flag(force)
        if forced is None:
            return _error(OfferInputInvalid("force", BAD_FLAG))
        chosen = SCOPES.get("full" if scope is None else scope.strip().lower())
        if chosen is None:
            return _error(OfferInputInvalid("scope", BAD_SCOPE))
        return _start(service, parsed, force=forced, scope=chosen)

    @router.get(JOB_PATH, response_model=JobEnvelope, responses=READ_ERRORS)
    def get_job(job_id: str) -> JSONResponse:
        parsed = parse_job_id(job_id)
        if parsed is None:
            return _not_found()
        return _snapshot(service, parsed)

    @router.get(
        EVENTS_PATH,
        response_model=None,
        response_class=StreamingResponse,
        responses={HTTP_OK: STREAM_CONTENT, **READ_ERRORS},
    )
    def stream_events(request: Request, job_id: str) -> StreamingResponse | JSONResponse:
        parsed = parse_job_id(job_id)
        if parsed is None:
            return _not_found()
        after = parse_last_event_id(request.headers.get(LAST_EVENT_ID))
        if after is None:
            return failure(INVALID_INPUT, f"{LAST_EVENT_ID}: {BAD_LAST_EVENT_ID}", HTTP_INVALID)
        try:
            service.job(parsed)
        except Exception as err:  # every failure becomes an envelope; none leaks a message
            return _error(err)
        return StreamingResponse(
            event_stream(
                service, parsed, after, poll_s=poll, heartbeat_s=heartbeat, request=request
            ),
            media_type=EVENT_STREAM,
            headers=STREAM_HEADERS,
        )

    return router
