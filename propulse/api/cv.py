"""The CV import and claims endpoints, behind the first-run gate.

- ``POST /api/cv/import`` imports the CV at ``PROPULSE_CV_SOURCE`` and holds the draft;
- ``POST /api/cv/import/{draft_id}/confirm`` persists it, then deletes the source files;
- ``DELETE /api/cv/import/{draft_id}`` discards a declined draft;
- ``GET /api/cv/claims`` lists the current version's claims and their ``required`` flags;
- ``PUT /api/cv/claims/{fingerprint}/required`` sets one flag.

Every state-changing route requires the header ``X-ProPulse-Client``, which a browser cannot
send cross-site without a CORS preflight the app never grants; without it the answer is 403
``forbidden``. The import, confirm and discard routes accept ``cli`` and ``app`` (the first-run
panel, story 2.8), with the same-origin check of :mod:`propulse.api.guard`; the claims flag
accepts ``cli`` only. The import, confirm and discard routes are the ones the gate lets through
while it is red, in normal mode, so the first-run panel can import the CV. The work is done by a
:class:`CvService` that the composition root injects, so this ring never imports an adapter.
Errors use the ``{ok, data, error, meta}`` envelope with the codes below; ``cv_not_faithful``
carries the offending strings in ``error.detail``, for Bruno's eyes only. An unexpected error is
``source_unavailable``, with no message leaked. The flag's body is read after the header
check, so a malformed body without the header is 403, and with it ``invalid_input``, both in
the envelope.
"""

import re
from collections.abc import Callable
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from propulse.api import guard
from propulse.api.common import (
    APP_CLIENT_VALUE,
    CLIENT_VALUE,
    COST_CAP_EXCEEDED,
    HTTP_CONFLICT,
    HTTP_ERROR,
    HTTP_FORBIDDEN,
    HTTP_INVALID,
    HTTP_NOT_FOUND,
    HTTP_UNAVAILABLE,
    INVALID_INPUT,
    NO_CV_IMPORTED,
    NO_STORE,
    STORE_UNAVAILABLE,
    Classified,
    ErrorTable,
    classify,
    error_responses,
    failure,
    ok,
)
from propulse.api.envelope import Envelope, envelope
from propulse.domain.claims import ClaimStatus
from propulse.domain.hashing import SHORT_HASH_LENGTH
from propulse.domain.inputs import ConfirmResult, DraftStarted
from propulse.ports.errors import (
    AmbiguousSource,
    ClaimNotFound,
    CostCapExceeded,
    CvNotFaithful,
    DocumentUnreadable,
    DraftNotFound,
    ImportInProgress,
    LlmError,
    NoCvImported,
    StoreError,
)

IMPORT_PATH: Final = "/api/cv/import"
DRAFT_PATH: Final = "/api/cv/import/{draft_id}"
CONFIRM_PATH: Final = "/api/cv/import/{draft_id}/confirm"
CLAIMS_PATH: Final = "/api/cv/claims"
REQUIRED_PATH: Final = "/api/cv/claims/{fingerprint}/required"
IMPORT_CLIENTS: Final = (APP_CLIENT_VALUE, CLIENT_VALUE)
FINGERPRINT: Final = re.compile(f"[0-9a-f]{{{SHORT_HASH_LENGTH}}}")
SOURCE_FAILED: Final = "the CV source could not be handled: check the inbox and the app's output"
SOURCE_UNAVAILABLE: Final = "source_unavailable"
_BAD_FINGERPRINT: Final = f"a fingerprint is {SHORT_HASH_LENGTH} lowercase hexadecimal characters"
_BAD_REQUIRED_BODY: Final = 'the body must be {"required": true} or {"required": false}'
MAX_REQUIRED_BODY_BYTES: Final = 1024
_BAD_DRAFT_ID: Final = "the draft id is not a UUID"


class CvService(Protocol):
    """What the endpoints need; ``propulse.pipeline.cv_inputs.CvInputsService`` provides it."""

    def start_import(self) -> DraftStarted:
        """Import the configured CV and hold the draft."""
        ...

    def confirm(self, draft_id: UUID) -> ConfirmResult:
        """Persist a held draft, then delete its source files."""
        ...

    def discard_draft(self, draft_id: UUID) -> None:
        """Drop a held draft."""
        ...

    def claims(self) -> list[ClaimStatus]:
        """The current version's claims with their flags."""
        ...

    def set_required(self, fingerprint: str, required: bool) -> ClaimStatus:
        """Set one claim's flag."""
        ...


class RequiredBody(BaseModel):
    """The body of ``PUT .../required``."""

    model_config = ConfigDict(extra="forbid")

    required: StrictBool


REQUIRED_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": RequiredBody.model_json_schema()}},
    }
}


def parse_required(raw: bytes) -> RequiredBody | None:
    """The body in ``raw``; ``None`` unless it is exactly ``{"required": <bool>}``."""
    if len(raw) > MAX_REQUIRED_BODY_BYTES:
        return None
    try:
        return RequiredBody.model_validate_json(raw)
    except ValidationError:  # the body is never echoed back
        return None


class DraftStartedEnvelope(Envelope[DraftStarted]):
    """The envelope of ``POST /api/cv/import``: the held draft and its summary."""


class ConfirmResultEnvelope(Envelope[ConfirmResult]):
    """The envelope of ``POST /api/cv/import/{draft_id}/confirm``."""


class DiscardEnvelope(Envelope[None]):
    """The envelope of ``DELETE /api/cv/import/{draft_id}``: no data."""


ERROR_RESPONSES: Final = error_responses(
    HTTP_FORBIDDEN, HTTP_NOT_FOUND, HTTP_CONFLICT, HTTP_INVALID, HTTP_ERROR, HTTP_UNAVAILABLE
)


# The error codes, by exception type; the first match wins.
ERRORS: Final[ErrorTable] = (
    (DocumentUnreadable, "document_unreadable", HTTP_INVALID),
    (AmbiguousSource, "ambiguous_source", HTTP_CONFLICT),
    (CvNotFaithful, "cv_not_faithful", HTTP_INVALID),
    (ImportInProgress, "import_in_progress", HTTP_CONFLICT),
    (CostCapExceeded, COST_CAP_EXCEEDED, HTTP_UNAVAILABLE),
    (LlmError, "llm_unavailable", HTTP_UNAVAILABLE),
    (DraftNotFound, "draft_not_found", HTTP_NOT_FOUND),
    (NoCvImported, NO_CV_IMPORTED, HTTP_NOT_FOUND),
    (ClaimNotFound, "claim_not_found", HTTP_NOT_FOUND),
    (StoreError, STORE_UNAVAILABLE, HTTP_ERROR),
)
FALLBACK: Final[Classified] = (SOURCE_UNAVAILABLE, SOURCE_FAILED, HTTP_ERROR)


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope.

    Args:
        err: The error the service raised.

    Returns:
        The envelope with the error's code and message, and ``detail`` for
        ``cv_not_faithful``. A store error, an ``OSError`` or anything unexpected keeps its
        message to itself: ``store_unavailable`` or ``source_unavailable``, both 500.
    """
    code, message, status = classify(err, ERRORS, FALLBACK)
    if not isinstance(err, CvNotFaithful):
        return failure(code, message, status)
    error = {"code": code, "message": message, "detail": list(err.unsupported)}
    return JSONResponse(envelope(ok=False, error=error), status_code=status, headers=NO_STORE)


def _guarded(call: Callable[[], object]) -> JSONResponse:
    try:
        return ok(call())
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _refused(request: Request) -> JSONResponse | None:
    """Refuse an import-route request from neither the app nor the CLI, or from another site."""
    return guard.refused(request, IMPORT_CLIENTS)


def _draft_id(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def build_cv_router(service: CvService) -> APIRouter:
    """Build the CV routes around ``service``.

    Args:
        service: The injected CV service.

    Returns:
        The router; its handlers are blocking, so FastAPI runs them in the thread pool.
    """
    router = APIRouter()

    @router.post(IMPORT_PATH, response_model=DraftStartedEnvelope, responses=ERROR_RESPONSES)
    def start_import(request: Request) -> JSONResponse:
        refusal = _refused(request)
        if refusal is not None:
            return refusal
        return _guarded(lambda: _dump(service.start_import()))

    @router.post(CONFIRM_PATH, response_model=ConfirmResultEnvelope, responses=ERROR_RESPONSES)
    def confirm(request: Request, draft_id: str) -> JSONResponse:
        refusal = _refused(request)
        if refusal is not None:
            return refusal
        parsed = _draft_id(draft_id)
        if parsed is None:
            return error_response(DraftNotFound(_BAD_DRAFT_ID))
        return _guarded(lambda: _dump(service.confirm(parsed)))

    @router.delete(DRAFT_PATH, response_model=DiscardEnvelope, responses=ERROR_RESPONSES)
    def discard(request: Request, draft_id: str) -> JSONResponse:
        refusal = _refused(request)
        if refusal is not None:
            return refusal
        parsed = _draft_id(draft_id)
        if parsed is None:
            return error_response(DraftNotFound(_BAD_DRAFT_ID))
        return _guarded(lambda: service.discard_draft(parsed))

    @router.get(CLAIMS_PATH)
    def claims() -> JSONResponse:
        return _guarded(lambda: [_dump(claim) for claim in service.claims()])

    @router.put(REQUIRED_PATH, openapi_extra=REQUIRED_BODY)
    async def set_required(request: Request, fingerprint: str) -> JSONResponse:
        refusal = guard.refused(request, (CLIENT_VALUE,))
        if refusal is not None:
            return refusal
        if FINGERPRINT.fullmatch(fingerprint) is None:
            return error_response(ClaimNotFound(_BAD_FINGERPRINT))
        body = parse_required(await request.body())
        if body is None:
            return failure(INVALID_INPUT, _BAD_REQUIRED_BODY, HTTP_INVALID)
        required = body.required
        return await run_in_threadpool(
            _guarded, lambda: _dump(service.set_required(fingerprint, required))
        )

    return router
