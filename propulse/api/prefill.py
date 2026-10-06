"""One ``Pré-remplir`` press (stories 6.5, 9.5): ``POST /api/offers/{ref}/form/prefill``.

The route is synchronous: one bounded operation with no model call. It reads the Offer's form
(a visible window opens, the form is read, the window closes), then, when every open question
of that read has a current draft, freezes the package (or reuses its latest version), opens a
new window on the apply URL, types the frozen values and hands that window to Bruno (story
9.5). It is reached only by Bruno's action on the Brief: no ``GET`` and no other route ever
fills a form. It requires ``X-ProPulse-Client: app`` or ``cli`` and a same-origin request
(:mod:`propulse.api.guard`). ``?step=fill`` is ``Remplir le formulaire``: it fills against the
latest read, with no re-read, when the server's step says so, and reads first otherwise.

- It answers ``ok: true`` with the press (:class:`PrefillPressView`): ``filled`` with the
  :class:`~propulse.domain.prefill.PrefillOutcome` whatever the driver's status (story 6.6
  renders the statuses); ``drafting`` with the answers-only job's id, when the read revealed
  questions without a current draft (nothing frozen, nothing filled); or ``read_stopped`` with
  the read, when it did not end ``ok`` or stored nothing. None carries a value.
- ``409 form_not_readable`` (``meta`` carrying the closed ``reason`` and, for a job board, its
  ``board``), ``409 form_changed`` (the frozen list is not the form's latest stored read: press
  again), ``409 already_submitted`` (the Application was marked submitted, or moved past it),
  ``409 prefill_in_progress`` (a press of the same Application is running) and
  ``409 check_employer_site`` (the latest pre-fill ended ``page_acted`` and Bruno has not said
  he checked the employer's site, story 6.6); nothing is typed. ``form_not_read`` cannot be
  reached from the Brief any more: the press reads first. A stored list that cannot be read
  answers ``500 store_unavailable``.
- Every refusal of Copy Package's freeze answers with its own code, unchanged
  (:func:`propulse.api.package.classify_error`): ``generation_running``, ``answers_stale``,
  ``claim_check_failed``, ``not_adapted`` (no package yet), ``export_failed`` and the rest.

``POST /api/offers/{ref}/form/prefill/acknowledge`` (story 6.6) records that Bruno checked
the employer's site after a ``page_acted`` pre-fill: ``ok: true`` with ``{"acknowledged":
bool}`` (``false`` when no check was pending). Same guard as the pre-fill.

The Application's status never changes here: only Bruno's own mark reaches
``submitted_manually`` (story 3.11).
"""

from typing import Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, model_validator

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope
from propulse.api.form_reading import FormRead, form_read, not_readable
from propulse.api.offers import BAD_REF, parse_ref
from propulse.api.package import classify_error
from propulse.domain.prefill import PrefillOutcome
from propulse.domain.prefill_press import PrefillStep, PressResult
from propulse.pipeline.prefill_flow import PrefillPress
from propulse.ports.errors import (
    AlreadySubmitted,
    CheckEmployerSite,
    FormChanged,
    FormNotRead,
    FormNotReadable,
    OfferInputInvalid,
    PrefillInProgress,
)

PREFILL_PATH: Final = "/api/offers/{ref}/form/prefill"
FORM_NOT_READ: Final = "form_not_read"
FORM_CHANGED: Final = "form_changed"
ALREADY_SUBMITTED: Final = "already_submitted"
PREFILL_IN_PROGRESS: Final = "prefill_in_progress"
CHECK_EMPLOYER_SITE: Final = "check_employer_site"
ACKNOWLEDGE_PATH: Final = "/api/offers/{ref}/form/prefill/acknowledge"
PREFILL_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
BAD_STEP: Final = "must be read_then_fill or fill"
STEPS: Final = {step.value: step for step in PrefillStep}
PREFILL_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)


class Prefiller(Protocol):
    """Reads, then pre-fills an Offer's form; ``propulse.pipeline.prefill_flow.PrefillFlow``."""

    def press(self, ref: UUID | int, *, step: PrefillStep = ...) -> PrefillPress:
        """Read the form, then fill it or stop for drafting; or fill against the last read."""
        ...

    def acknowledge(self, ref: UUID | int) -> bool:
        """Record that Bruno checked the employer's site; whether a row was appended."""
        ...


class PrefillPressView(BaseModel):
    """What one press answers (story 9.5).

    Attributes:
        step: What the press did: ``read_then_fill``, or ``fill`` against the latest read.
        result: ``filled``, ``drafting`` (the new questions are being drafted, nothing filled)
            or ``read_stopped`` (the read did not end ``ok``, or stored nothing).
        read: The read: its status, banner and list of labels, kinds and budgets, never a value
            (the press answers no personal value); ``None`` when the press used the latest read.
        prefill: The fill's outcome, when ``filled``.
        job_id: The answers-only job drafting the questions, when ``drafting``.
        joined: That job was an automatic one in flight, now Bruno's.
        queued_after: His request waits behind that job.
    """

    step: PrefillStep
    result: PressResult
    read: FormRead | None = None
    prefill: PrefillOutcome | None = None
    job_id: UUID | None = None
    joined: bool = False
    queued_after: bool = False

    @model_validator(mode="after")
    def _parts_of_its_result(self) -> "PrefillPressView":
        """Each result carries exactly what it names."""
        filled = self.result is PressResult.FILLED
        if filled != (self.prefill is not None):
            raise ValueError("a fill's outcome is answered exactly when the press filled")
        if (self.result is PressResult.DRAFTING) != (self.job_id is not None):
            raise ValueError("a drafting press names its job, and only it")
        if self.result is PressResult.READ_STOPPED and self.read is None:
            raise ValueError("a press stopped by its read answers that read")
        if self.read is not None and any(field.value for field in self.read.field_list.fields):
            raise ValueError("a press answers no value")
        return self


class PrefillEnvelope(Envelope[PrefillPressView]):
    """The envelope of ``POST /api/offers/{ref}/form/prefill``."""


class SiteChecked(BaseModel):
    """What the acknowledgement answers.

    Attributes:
        acknowledged: Whether a pending check was recorded (``false``: none was pending).
    """

    acknowledged: bool


class SiteCheckedEnvelope(Envelope[SiteChecked]):
    """The envelope of ``POST /api/offers/{ref}/form/prefill/acknowledge``."""


def press_view(pressed: PrefillPress) -> PrefillPressView:
    """The wire form of ``pressed``: labels, statuses and counts, never a value."""
    read = None
    if pressed.read is not None:
        shown = form_read(None, pressed.offer_id, pressed.read)
        fields = tuple(field.model_copy(update={"value": ""}) for field in shown.field_list.fields)
        listed = shown.field_list.model_copy(update={"fields": fields})
        read = shown.model_copy(update={"field_list": listed})
    job = pressed.job
    return PrefillPressView(
        step=pressed.step,
        result=pressed.result,
        read=read,
        prefill=pressed.prefill,
        job_id=None if job is None else job.job_id,
        joined=job is not None and job.joined,
        queued_after=job is not None and job.queued_after,
    )


def _prefill(service: Prefiller, ref: UUID | int, step: PrefillStep) -> JSONResponse:
    try:
        pressed = service.press(ref, step=step)
    except FormNotReadable as err:
        return not_readable(err)
    except FormNotRead as err:
        return failure(FORM_NOT_READ, str(err), HTTP_CONFLICT)
    except FormChanged as err:
        return failure(FORM_CHANGED, str(err), HTTP_CONFLICT)
    except AlreadySubmitted as err:
        return failure(ALREADY_SUBMITTED, str(err), HTTP_CONFLICT)
    except PrefillInProgress as err:
        return failure(PREFILL_IN_PROGRESS, str(err), HTTP_CONFLICT)
    except CheckEmployerSite as err:
        return failure(CHECK_EMPLOYER_SITE, str(err), HTTP_CONFLICT)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    try:  # the window may be open already: still an envelope, never a bare 500
        view = press_view(pressed)
    except Exception as err:
        return failure(*classify_error(err))
    return ok(view.model_dump(mode="json"))


def _acknowledge(service: Prefiller, ref: UUID | int) -> JSONResponse:
    try:
        acknowledged = service.acknowledge(ref)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return failure(*classify_error(err))
    return ok(SiteChecked(acknowledged=acknowledged).model_dump(mode="json"))


def build_prefill_router(service: Prefiller) -> APIRouter:
    """The pre-fill route around ``service``; the blocking operation runs in the thread pool."""
    router = APIRouter()

    @router.post(PREFILL_PATH, response_model=PrefillEnvelope, responses=PREFILL_ERRORS)
    async def prefill_form(request: Request, ref: str, step: str | None = None) -> JSONResponse:
        refusal = guard.refused(request, PREFILL_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        chosen = STEPS.get(PrefillStep.READ_THEN_FILL.value if step is None else step.strip())
        if chosen is None:
            return failure(*classify_error(OfferInputInvalid("step", BAD_STEP)))
        return await run_in_threadpool(_prefill, service, parsed, chosen)

    @router.post(ACKNOWLEDGE_PATH, response_model=SiteCheckedEnvelope, responses=PREFILL_ERRORS)
    async def acknowledge_site_check(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, PREFILL_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return failure(*classify_error(OfferInputInvalid("ref", BAD_REF)))
        return await run_in_threadpool(_acknowledge, service, parsed)

    return router
