"""The criteria endpoints, behind the first-run gate (story 2.4).

- ``GET /api/criteria`` reads the current version: ``data`` is ``{version, created_at,
  criteria}``; 409 ``criteria_missing`` before the first, naming the command that stores them;
- ``PUT /api/criteria`` validates a JSON object of criteria fields and stores it as a new
  version: 201 with that version. An unknown, missing or invalid field is 422
  ``invalid_input`` naming it, and nothing is stored.

``PUT`` requires the header ``X-ProPulse-Client: cli``. Criteria are only ever what Bruno
states: nothing here reads the CV or the network. The work is done by a
:class:`CriteriaService` the composition root injects.
"""

from typing import Any, Final, Protocol

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from propulse.api.cv import CLIENT_HEADER, CLIENT_VALUE, FORBIDDEN_MESSAGE, NO_STORE, STORE_FAILED
from propulse.domain.scoring import CriteriaVersion
from propulse.ports.errors import CriteriaInvalid, CriteriaMissing, StoreError

CRITERIA_PATH: Final = "/api/criteria"
INVALID_INPUT: Final = "invalid_input"
CRITERIA_MISSING: Final = "criteria_missing"
MAX_BODY_BYTES: Final = 200_000
HTTP_OK: Final = 200
HTTP_CREATED: Final = 201
HTTP_FORBIDDEN: Final = 403
HTTP_CONFLICT: Final = 409
HTTP_INVALID: Final = 422
HTTP_ERROR: Final = 500
FAILED_MESSAGE: Final = "the criteria could not be handled: check the app's output"


class CriteriaService(Protocol):
    """What the endpoints need; ``propulse.pipeline.offer_scoring.OfferScoring`` has it."""

    def current_criteria(self) -> CriteriaVersion:
        """The current version, or :class:`CriteriaMissing`."""
        ...

    def set_criteria(self, raw: object) -> CriteriaVersion:
        """Validate and store a new version."""
        ...


ERRORS: Final[tuple[tuple[type[Exception], str, int], ...]] = (
    (CriteriaInvalid, INVALID_INPUT, HTTP_INVALID),
    (CriteriaMissing, CRITERIA_MISSING, HTTP_CONFLICT),
    (StoreError, "store_unavailable", HTTP_ERROR),
)


def _respond(
    ok: bool, *, data: object = None, error: dict[str, str] | None = None, status: int
) -> JSONResponse:
    body: dict[str, Any] = {"ok": ok, "data": data, "error": error, "meta": {}}
    return JSONResponse(body, status_code=status, headers=NO_STORE)


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope; a store or unexpected error leaks no message."""
    for kind, code, status in ERRORS:
        if isinstance(err, kind):
            message = STORE_FAILED if isinstance(err, StoreError) else str(err)
            return _respond(False, error={"code": code, "message": message}, status=status)
    error = {"code": "criteria_failed", "message": FAILED_MESSAGE}
    return _respond(False, error=error, status=HTTP_ERROR)


def version_json(version: CriteriaVersion) -> dict[str, Any]:
    """The API form of a criteria version."""
    return version.model_dump(mode="json")


def _read(service: CriteriaService) -> JSONResponse:
    try:
        return _respond(True, data=version_json(service.current_criteria()), status=HTTP_OK)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)


def _write(service: CriteriaService, raw: object) -> JSONResponse:
    try:
        return _respond(True, data=version_json(service.set_criteria(raw)), status=HTTP_CREATED)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)


def build_criteria_router(service: CriteriaService) -> APIRouter:
    """Build the criteria routes around ``service``.

    Args:
        service: The injected criteria service.

    Returns:
        The router. The blocking service calls run in the thread pool.
    """
    router = APIRouter()

    @router.get(CRITERIA_PATH)
    def read() -> JSONResponse:
        return _read(service)

    @router.put(CRITERIA_PATH)
    async def write(request: Request) -> JSONResponse:
        if request.headers.get(CLIENT_HEADER) != CLIENT_VALUE:
            error = {"code": "forbidden", "message": FORBIDDEN_MESSAGE}
            return _respond(False, error=error, status=HTTP_FORBIDDEN)
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return error_response(CriteriaInvalid("criteria", "is too large"))
        try:
            parsed = await request.json()
        except ValueError:  # the body is never echoed back
            return error_response(CriteriaInvalid("criteria", "must be a JSON object"))
        return await run_in_threadpool(_write, service, parsed)

    return router
