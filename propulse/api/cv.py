"""The CV import and claims endpoints, behind the first-run gate.

- ``POST /api/cv/import`` imports the CV at ``PROPULSE_CV_SOURCE`` and holds the draft;
- ``POST /api/cv/import/{draft_id}/confirm`` persists it, then deletes the source files;
- ``DELETE /api/cv/import/{draft_id}`` discards a declined draft;
- ``GET /api/cv/claims`` lists the current version's claims and their ``required`` flags;
- ``PUT /api/cv/claims/{fingerprint}/required`` sets one flag.

Every state-changing route requires the header ``X-ProPulse-Client: cli``, which a browser
cannot send cross-site without a CORS preflight the app never grants; without it the answer is
403 ``forbidden``. The work is done by a :class:`CvService` that the composition root injects,
so this ring never imports an adapter. Errors use the ``{ok, data, error, meta}`` envelope with
the codes below; ``cv_not_faithful`` carries the offending strings in ``error.detail``, for
Bruno's eyes only. An unexpected error is ``source_unavailable``, with no message leaked.
"""

import re
from collections.abc import Callable
from typing import Any, Final, Protocol
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool

from propulse.domain.claims import ClaimStatus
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
CLIENT_HEADER: Final = "X-ProPulse-Client"
CLIENT_VALUE: Final = "cli"
APP_CLIENT_VALUE: Final = "app"  # the frontend served at ``/`` (story 2.5)
FINGERPRINT: Final = re.compile(r"[0-9a-f]{16}")
NO_STORE: Final = {"Cache-Control": "no-store"}
STORE_FAILED: Final = "the encrypted store could not be read or written: check the app's output"
SOURCE_FAILED: Final = "the CV source could not be handled: check the inbox and the app's output"
FORBIDDEN_MESSAGE: Final = f"this route requires the header {CLIENT_HEADER}: {CLIENT_VALUE}"
APP_FORBIDDEN_MESSAGE: Final = f"this route requires the header {CLIENT_HEADER}: {APP_CLIENT_VALUE}"
HTTP_FORBIDDEN: Final = 403
HTTP_ERROR: Final = 500
_BAD_FINGERPRINT: Final = "a fingerprint is 16 lowercase hexadecimal characters"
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


# The error codes, by exception type; the first match wins.
ERRORS: Final[tuple[tuple[type[Exception], str, int], ...]] = (
    (DocumentUnreadable, "document_unreadable", 422),
    (AmbiguousSource, "ambiguous_source", 409),
    (CvNotFaithful, "cv_not_faithful", 422),
    (ImportInProgress, "import_in_progress", 409),
    (CostCapExceeded, "cost_cap_exceeded", 503),
    (LlmError, "llm_unavailable", 503),
    (DraftNotFound, "draft_not_found", 404),
    (NoCvImported, "no_cv_imported", 404),
    (ClaimNotFound, "claim_not_found", 404),
    (StoreError, "store_unavailable", HTTP_ERROR),
)


def _body(*, ok: bool, data: object = None, error: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": ok, "data": data, "error": error, "meta": {}}


def _ok(data: object) -> JSONResponse:
    return JSONResponse(_body(ok=True, data=data), headers=NO_STORE)


def _failure(code: str, message: str, status: int) -> JSONResponse:
    error = {"code": code, "message": message}
    return JSONResponse(_body(ok=False, error=error), status_code=status, headers=NO_STORE)


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope.

    Args:
        err: The error the service raised.

    Returns:
        The envelope with the error's code and message, and ``detail`` for
        ``cv_not_faithful``. A store error, an ``OSError`` or anything unexpected keeps its
        message to itself: ``store_unavailable`` or ``source_unavailable``, both 500.
    """
    for kind, code, status in ERRORS:
        if isinstance(err, kind):
            message = STORE_FAILED if isinstance(err, StoreError) else str(err)
            error: dict[str, Any] = {"code": code, "message": message}
            if isinstance(err, CvNotFaithful):
                error["detail"] = list(err.unsupported)
            return JSONResponse(_body(ok=False, error=error), status_code=status, headers=NO_STORE)
    return _failure("source_unavailable", SOURCE_FAILED, HTTP_ERROR)


def _guarded(call: Callable[[], object]) -> JSONResponse:
    try:
        return _ok(call())
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _from_cli(request: Request) -> bool:
    return request.headers.get(CLIENT_HEADER) == CLIENT_VALUE


def _forbidden() -> JSONResponse:
    return _failure("forbidden", FORBIDDEN_MESSAGE, HTTP_FORBIDDEN)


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

    @router.post(IMPORT_PATH)
    def start_import(request: Request) -> JSONResponse:
        if not _from_cli(request):
            return _forbidden()
        return _guarded(lambda: _dump(service.start_import()))

    @router.post(CONFIRM_PATH)
    def confirm(request: Request, draft_id: str) -> JSONResponse:
        if not _from_cli(request):
            return _forbidden()
        parsed = _draft_id(draft_id)
        if parsed is None:
            return error_response(DraftNotFound(_BAD_DRAFT_ID))
        return _guarded(lambda: _dump(service.confirm(parsed)))

    @router.delete(DRAFT_PATH)
    def discard(request: Request, draft_id: str) -> JSONResponse:
        if not _from_cli(request):
            return _forbidden()
        parsed = _draft_id(draft_id)
        if parsed is None:
            return error_response(DraftNotFound(_BAD_DRAFT_ID))
        return _guarded(lambda: service.discard_draft(parsed))

    @router.get(CLAIMS_PATH)
    def claims() -> JSONResponse:
        return _guarded(lambda: [_dump(claim) for claim in service.claims()])

    @router.put(REQUIRED_PATH)
    def set_required(request: Request, fingerprint: str, body: RequiredBody) -> JSONResponse:
        if not _from_cli(request):
            return _forbidden()
        if FINGERPRINT.fullmatch(fingerprint) is None:
            return error_response(ClaimNotFound(_BAD_FINGERPRINT))
        return _guarded(lambda: _dump(service.set_required(fingerprint, body.required)))

    return router
