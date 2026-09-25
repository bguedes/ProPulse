"""The Watcher endpoints, behind the first-run gate (story 2.3).

- ``POST /api/watcher/run`` runs one discover now, synchronously, and answers the run row,
  with its ``remedy`` when it is not ``ok`` and the digests whose format changed, by ``Date``
  header; it requires the header ``X-ProPulse-Client: cli``, like every state-changing route.
  ``?since=YYYY-MM-DD`` reads the mailbox from the earlier of that day and the computed one,
  for this run only: a day more than ``MAX_LOOKBACK_DAYS`` back, in the future, malformed or
  given twice is ``invalid_input`` (422) and nothing runs;
- ``GET /api/watcher`` answers the Source state, the last run and the last successful pull.

A mailbox failure is a run, not an error: it answers 200 with a degraded status. Errors use
the ``{ok, data, error, meta}`` envelope: ``watcher_busy`` (409, a run is in progress; a manual
run never queues behind it), ``store_unavailable`` (500) and, for anything unexpected,
``watcher_failed`` (500), recorded as ``api.request_failed`` by type name, with no message
leaked. The work is done by a
:class:`WatcherService` the composition root injects, so this ring never imports an adapter.
"""

import re
from collections.abc import Callable
from datetime import date
from typing import Any, Final, Protocol

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from propulse import observability
from propulse.api.cv import CLIENT_HEADER, CLIENT_VALUE, FORBIDDEN_MESSAGE, NO_STORE, STORE_FAILED
from propulse.domain.components import Component
from propulse.domain.watcher import WatcherRun, WatcherState, WatcherTrigger
from propulse.ports.errors import StoreError, WatcherBusy, WatcherSinceInvalid

WATCHER_PATH: Final = "/api/watcher"
WATCHER_RUN_PATH: Final = "/api/watcher/run"
WATCHER_FAILED: Final = "watcher_failed"
WATCHER_FAILED_MESSAGE: Final = "the Watcher run could not be completed: check the app's output"
WATCHER_BUSY: Final = "watcher_busy"
INVALID_INPUT: Final = "invalid_input"
SINCE_PARAM: Final = "since"
SINCE_MALFORMED: Final = "since must be a date written YYYY-MM-DD"
SINCE_REPEATED: Final = "since may be given once"
_ISO_DAY: Final = re.compile(r"\d{4}-\d{2}-\d{2}")
UNEXPECTED_EVENT: Final = "api.request_failed"
HTTP_FORBIDDEN: Final = 403
HTTP_CONFLICT: Final = 409
HTTP_INVALID: Final = 422
HTTP_ERROR: Final = 500


class WatcherService(Protocol):
    """What the endpoints need; ``propulse.pipeline.stages.discover.DiscoverStage`` has it."""

    def run(self, trigger: WatcherTrigger, since: date | None = None) -> WatcherRun:
        """Run once and record it; ``since`` overrides the computed window for this run."""
        ...

    def state(self) -> WatcherState:
        """The Source state, the last run and the last successful pull."""
        ...


def run_json(run: WatcherRun) -> dict[str, Any]:
    """The API form of ``run``: its fields, then ``remedy`` (``None`` when ``ok``)."""
    return {**run.model_dump(mode="json"), "remedy": run.remedy}


def state_json(state: WatcherState) -> dict[str, Any]:
    """The API form of ``state``; its last run carries its ``remedy`` too."""
    data = state.model_dump(mode="json")
    data["last_run"] = None if state.last_run is None else run_json(state.last_run)
    return data


def _body(*, ok: bool, data: object = None, error: dict[str, str] | None = None) -> dict[str, Any]:
    return {"ok": ok, "data": data, "error": error, "meta": {}}


def _failure(code: str, message: str, status: int) -> JSONResponse:
    error = {"code": code, "message": message}
    return JSONResponse(_body(ok=False, error=error), status_code=status, headers=NO_STORE)


def parse_since(value: str | None) -> date | None:
    """The ``since`` query value as a date; ``None`` when absent.

    Raises:
        ValueError: The value is not a real date written ``YYYY-MM-DD``.
    """
    if value is None:
        return None
    if _ISO_DAY.fullmatch(value) is None:
        raise ValueError(SINCE_MALFORMED)
    try:
        return date.fromisoformat(value)
    except ValueError as err:
        raise ValueError(SINCE_MALFORMED) from err


def _guarded(call: Callable[[], object]) -> JSONResponse:
    try:
        data = call()
    except WatcherSinceInvalid as err:
        return _failure(INVALID_INPUT, str(err), HTTP_INVALID)
    except WatcherBusy as err:
        return _failure(WATCHER_BUSY, str(err), HTTP_CONFLICT)
    except StoreError:
        return _failure("store_unavailable", STORE_FAILED, HTTP_ERROR)
    except Exception as err:  # every failure becomes an envelope; none leaks a message
        observability.emit(
            UNEXPECTED_EVENT,
            component=Component.API,
            level="error",
            status=WATCHER_FAILED,
            payload=observability.describe_error(err),
        )
        return _failure(WATCHER_FAILED, WATCHER_FAILED_MESSAGE, HTTP_ERROR)
    return JSONResponse(_body(ok=True, data=data), headers=NO_STORE)


def build_watcher_router(service: WatcherService) -> APIRouter:
    """Build the Watcher routes around ``service``; the blocking calls run in the thread pool."""
    router = APIRouter()

    @router.post(WATCHER_RUN_PATH)
    async def run_now(request: Request) -> JSONResponse:
        if request.headers.get(CLIENT_HEADER) != CLIENT_VALUE:
            return _failure("forbidden", FORBIDDEN_MESSAGE, HTTP_FORBIDDEN)
        try:
            values = request.query_params.getlist(SINCE_PARAM)
            if len(values) > 1:
                raise ValueError(SINCE_REPEATED)
            since = parse_since(values[0] if values else None)
        except ValueError as err:
            return _failure(INVALID_INPUT, str(err), HTTP_INVALID)
        return await run_in_threadpool(
            _guarded, lambda: run_json(service.run("manual", since=since))
        )

    @router.get(WATCHER_PATH)
    def watcher_state() -> JSONResponse:
        return _guarded(lambda: state_json(service.state()))

    return router
