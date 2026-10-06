"""Reading an Offer's form on Bruno's request (story 6.4): ``POST /api/offers/{ref}/form/read``.

The route is synchronous: a read is one bounded operation with no model call (the companion's
deadline and the client's timeout bound it), and it opens a visible browser window on the
Offer's apply URL. It is reached only by Bruno's action on the Brief: no ``GET`` and no other
route ever reads a form. It requires ``X-ProPulse-Client: app`` or ``cli`` and a same-origin
request (:mod:`propulse.api.guard`).

- A readable Offer answers ``ok: true`` with ``{status, field_list, stored, note}``: the
  driver's status, the Offer's field list as the resolver now answers it (its values filled
  from the confirmed CV when it can be read), whether it was stored, and why not. A status
  other than ``ok`` (a wall, a refusal, ``driver_busy``...) is still ``ok: true``
  at the transport level: the read happened and its outcome is a domain fact, which story 6.6
  renders from the server's own classification: ``banner`` (its kind, and whether a retry or
  opening the page is offered), the closed ``remedy_code``, the wall markers, ``refused_as`` and
  ``empty_count`` (always 0: a read types nothing).
- While a press of the same Application runs (story 9.5), the read answers
  ``409 prefill_in_progress``: it takes the press's lock, so no second window opens.
- An Offer whose apply URL is missing, a job board or off the form-host allowlist answers
  ``409 form_not_readable``, ``meta`` carrying the closed ``reason`` and, for a job board, its
  ``board``; nothing is called.

The other codes are the Offer routes' (:data:`propulse.api.offers.ERRORS`).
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
    NO_STORE,
    error_responses,
    failure,
    ok,
    report_failure,
)
from propulse.api.envelope import Envelope, envelope
from propulse.api.offer_services import FieldValues
from propulse.api.offers import BAD_REF, error_response, parse_ref
from propulse.domain.ats import AtsTarget
from propulse.domain.driver import (
    DriverStatus,
    FallbackBanner,
    RemedyCode,
    WallMarker,
    banner_of,
)
from propulse.domain.offers import Offer
from propulse.pipeline.field_reading import FormReadOutcome, ReadNote
from propulse.ports.errors import FormNotReadable, OfferInputInvalid, PrefillInProgress

FORM_READ_PATH: Final = "/api/offers/{ref}/form/read"
FORM_NOT_READABLE: Final = "form_not_readable"
PREFILL_IN_PROGRESS: Final = "prefill_in_progress"
FILL_FAILED: Final = "form_read_fill_failed"
READ_CLIENTS: Final = frozenset({APP_CLIENT_VALUE, CLIENT_VALUE})
READ_ERRORS: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR
)


class FormReader(Protocol):
    """Reads an Offer's form; ``propulse.pipeline.field_reading.FieldReading`` has it."""

    def read(self, offer: Offer) -> FormReadOutcome:
        """Read the form behind ``offer``'s apply URL and store what it observed."""
        ...


class OfferFinder(Protocol):
    """One Offer by id or number; ``ManualOfferService`` has it."""

    def get(self, ref: UUID | int) -> Offer:
        """The Offer ``ref``."""
        ...


class FormRead(BaseModel):
    """What a read answers.

    Attributes:
        status: The driver's status.
        field_list: The Offer's field list after the read, its values filled when the CV can
            be read (else unfilled: a fill failure never makes a read look failed).
        stored: Whether the read was stored as the form's observed list.
        note: What an ``ok`` read adds: why nothing was stored, or that the questions changed.
        banner: How the Brief renders a status other than ``ok`` (story 6.6); ``None`` for ``ok``.
        remedy_code: What resolves a ``driver_unavailable``, as a closed code.
        wall_markers: What the wall check saw.
        refused_as: The job board a refused read was refused as.
        empty_count: The fields left empty: always 0 for a read.
    """

    status: DriverStatus
    field_list: AtsTarget
    stored: bool
    note: ReadNote | None = None
    banner: FallbackBanner | None = None
    remedy_code: RemedyCode | None = None
    wall_markers: tuple[WallMarker, ...] = ()
    refused_as: str | None = None
    empty_count: int = 0

    @model_validator(mode="after")
    def _banner_of_its_status(self) -> "FormRead":
        """The banner is the server's classification of the status, and a read types nothing."""
        if self.banner != banner_of(self.status):
            raise ValueError("a read's banner is its status's: none for ok, its own otherwise")
        if self.empty_count != 0:
            raise ValueError("a read types nothing: no field is left empty by it")
        return self


class FormReadEnvelope(Envelope[FormRead]):
    """The envelope of ``POST /api/offers/{ref}/form/read``."""


def not_readable(err: FormNotReadable) -> JSONResponse:
    """``409 form_not_readable``, ``meta`` carrying the reason and the board (also 6.5's)."""
    meta = {"reason": err.reason, "board": err.board}
    body = envelope(ok=False, error={"code": FORM_NOT_READABLE, "message": str(err)}, meta=meta)
    return JSONResponse(body, status_code=HTTP_CONFLICT, headers=NO_STORE)


def _read(
    offers: OfferFinder, reader: FormReader, values: FieldValues | None, ref: UUID | int
) -> JSONResponse:
    try:
        offer = offers.get(ref)
        outcome = reader.read(offer)
    except FormNotReadable as err:
        return not_readable(err)
    except PrefillInProgress as err:  # a press of the Offer runs: its read and fill first
        return failure(PREFILL_IN_PROGRESS, str(err), HTTP_CONFLICT)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    return ok(form_read(values, offer.id, outcome).model_dump(mode="json"))


def form_read(values: FieldValues | None, offer_id: UUID, outcome: FormReadOutcome) -> FormRead:
    """What a read answers, its list's values filled from the CV (also a press's, story 9.5)."""
    return FormRead(
        status=outcome.status,
        field_list=_filled(values, offer_id, outcome.field_list),
        stored=outcome.stored,
        note=outcome.note,
        banner=outcome.banner,
        remedy_code=outcome.remedy_code,
        wall_markers=outcome.wall_markers,
        refused_as=outcome.refused_as,
        empty_count=outcome.empty_count,
    )


def _filled(values: FieldValues | None, offer_id: UUID, field_list: AtsTarget) -> AtsTarget:
    """``field_list`` with the CV's values; unfilled when they cannot be read (recorded)."""
    if values is None:
        return field_list
    try:
        return values.fill(offer_id, field_list)
    except Exception as err:  # the read stands; only the values are missing, by type
        report_failure(FILL_FAILED, err)
        return field_list


def add_form_read_route(
    router: APIRouter,
    offers: OfferFinder,
    reader: FormReader,
    *,
    field_values: FieldValues | None = None,
) -> None:
    """Add the read route to ``router``; the blocking read runs in the thread pool."""

    @router.post(FORM_READ_PATH, response_model=FormReadEnvelope, responses=READ_ERRORS)
    async def read_form(request: Request, ref: str) -> JSONResponse:
        refusal = guard.refused(request, READ_CLIENTS)
        if refusal is not None:
            return refusal
        parsed = parse_ref(ref)
        if parsed is None:
            return error_response(OfferInputInvalid("ref", BAD_REF))
        return await run_in_threadpool(_read, offers, reader, field_values, parsed)
