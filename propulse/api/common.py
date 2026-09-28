"""What every route module of the api ring shares: statuses, codes, headers and failure paths.

A module keeps only what is its own (its error table, its fallback, its messages, its paths)
and builds its answers with :func:`ok`, :func:`failure` and :func:`classify`. An error the
service did not record is recorded with :func:`report_failure`, by its type only.
"""

from typing import Any, Final

from fastapi.responses import JSONResponse

from propulse import observability
from propulse.api.envelope import ErrorEnvelope, envelope
from propulse.domain.components import Component
from propulse.ports.errors import StoreError

HTTP_OK: Final = 200
HTTP_CREATED: Final = 201
HTTP_FORBIDDEN: Final = 403
HTTP_NOT_FOUND: Final = 404
HTTP_CONFLICT: Final = 409
HTTP_INVALID: Final = 422
HTTP_ERROR: Final = 500
HTTP_UNAVAILABLE: Final = 503

INVALID_INPUT: Final = "invalid_input"
STORE_UNAVAILABLE: Final = "store_unavailable"
CRITERIA_MISSING: Final = "criteria_missing"
NO_CV_IMPORTED: Final = "no_cv_imported"
COST_CAP_EXCEEDED: Final = "cost_cap_exceeded"
STORE_FAILED: Final = "the encrypted store could not be read or written: check the app's output"

CLIENT_HEADER: Final = "X-ProPulse-Client"
CLIENT_VALUE: Final = "cli"
APP_CLIENT_VALUE: Final = "app"  # the frontend served at ``/`` (story 2.5)
FORBIDDEN_MESSAGE: Final = f"this route requires the header {CLIENT_HEADER}: {CLIENT_VALUE}"
APP_FORBIDDEN_MESSAGE: Final = f"this route requires the header {CLIENT_HEADER}: {APP_CLIENT_VALUE}"

NO_STORE: Final = {"Cache-Control": "no-store"}
REQUEST_FAILED_EVENT: Final = "api.request_failed"

type ErrorTable = tuple[tuple[type[Exception], str, int], ...]
"""A module's error codes and HTTP statuses, by exception type; the first match wins."""
type Classified = tuple[str, str, int]
"""An error's code, displayable message and HTTP status."""
type Responses = dict[int | str, dict[str, Any]]
"""A route's documented error answers, for FastAPI's ``responses``."""


def error_responses(*statuses: int) -> Responses:
    """Document each of ``statuses`` as answered with an :class:`ErrorEnvelope`, in order."""
    return {status: {"model": ErrorEnvelope} for status in statuses}


def ok(data: object, *, status: int = HTTP_OK, meta: dict[str, Any] | None = None) -> JSONResponse:
    """The success envelope of ``data``, not to be cached."""
    return JSONResponse(
        envelope(ok=True, data=data, meta=meta), status_code=status, headers=NO_STORE
    )


def failure(code: str, message: str, status: int) -> JSONResponse:
    """The failure envelope of ``code`` and ``message``, not to be cached."""
    body = envelope(ok=False, error={"code": code, "message": message})
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def classify(err: Exception, table: ErrorTable, fallback: Classified) -> Classified:
    """The code, message and HTTP status of ``err`` by ``table``, else ``fallback``.

    A store error answers :data:`STORE_FAILED`, not its own message; an error ``table`` does
    not name answers ``fallback``, leaking nothing.
    """
    for kind, code, status in table:
        if isinstance(err, kind):
            message = STORE_FAILED if isinstance(err, StoreError) else str(err)
            return code, message, status
    return fallback


def report_failure(code: str, err: Exception) -> None:
    """Record ``err``, answered as ``code``, as ``api.request_failed``, by its type only."""
    observability.emit(
        REQUEST_FAILED_EVENT,
        component=Component.API,
        level="error",
        status=code,
        payload=observability.describe_error(err),
    )
