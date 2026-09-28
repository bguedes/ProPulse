"""The criteria endpoints, behind the first-run gate (story 2.4).

- ``GET /api/criteria`` reads the current version: ``data`` is ``{version, created_at,
  criteria}``; 409 ``criteria_missing`` before the first, naming the command that stores them;
- ``PUT /api/criteria`` validates a JSON object of criteria fields and stores it as a new
  version: 201 with that version. Criteria equal to the current version store nothing: 200
  with the current version and ``meta.unchanged`` true. An unknown, missing or invalid field is
  422 ``invalid_input`` naming it, and nothing is stored.

``PUT`` requires the header ``X-ProPulse-Client: cli``. Criteria are only ever what Bruno
states: nothing here reads the CV or the network. The work is done by a
:class:`CriteriaService` the composition root injects.
"""

from typing import Any, Final, Protocol

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from propulse.api import guard
from propulse.api.common import (
    CLIENT_VALUE,
    CRITERIA_MISSING,
    HTTP_CONFLICT,
    HTTP_CREATED,
    HTTP_ERROR,
    HTTP_INVALID,
    INVALID_INPUT,
    STORE_UNAVAILABLE,
    Classified,
    ErrorTable,
    classify,
    failure,
    ok,
)
from propulse.domain.scoring import CriteriaVersion
from propulse.pipeline.offer_scoring import CriteriaStored
from propulse.ports.errors import CriteriaInvalid, CriteriaMissing, StoreError

CRITERIA_PATH: Final = "/api/criteria"
UNCHANGED_META: Final = "unchanged"
MAX_BODY_BYTES: Final = 200_000
FAILED_MESSAGE: Final = "the criteria could not be handled: check the app's output"


class CriteriaService(Protocol):
    """What the endpoints need; ``propulse.pipeline.offer_scoring.OfferScoring`` has it."""

    def current_criteria(self) -> CriteriaVersion:
        """The current version, or :class:`CriteriaMissing`."""
        ...

    def set_criteria(self, raw: object) -> CriteriaStored:
        """Validate and store a new version, unless it equals the current one."""
        ...


ERRORS: Final[ErrorTable] = (
    (CriteriaInvalid, INVALID_INPUT, HTTP_INVALID),
    (CriteriaMissing, CRITERIA_MISSING, HTTP_CONFLICT),
    (StoreError, STORE_UNAVAILABLE, HTTP_ERROR),
)
FALLBACK: Final[Classified] = ("criteria_failed", FAILED_MESSAGE, HTTP_ERROR)


def error_response(err: Exception) -> JSONResponse:
    """Map a service error onto the envelope; a store or unexpected error leaks no message."""
    return failure(*classify(err, ERRORS, FALLBACK))


def version_json(version: CriteriaVersion) -> dict[str, Any]:
    """The API form of a criteria version."""
    return version.model_dump(mode="json")


def _read(service: CriteriaService) -> JSONResponse:
    try:
        return ok(version_json(service.current_criteria()))
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)


def _write(service: CriteriaService, raw: object) -> JSONResponse:
    try:
        stored = service.set_criteria(raw)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        return error_response(err)
    if stored.created:
        return ok(version_json(stored.current), status=HTTP_CREATED)
    return ok(version_json(stored.current), meta={UNCHANGED_META: True})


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
        refusal = guard.refused(request, (CLIENT_VALUE,))
        if refusal is not None:
            return refusal
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            return error_response(CriteriaInvalid("criteria", "is too large"))
        try:
            parsed = await request.json()
        except ValueError:  # the body is never echoed back
            return error_response(CriteriaInvalid("criteria", "must be a JSON object"))
        return await run_in_threadpool(_write, service, parsed)

    return router
