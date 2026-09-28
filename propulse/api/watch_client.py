"""The HTTP client of the ``watch`` command, on the serving app (AD-13).

``python -m propulse.main watch ...``, run inside the container, never opens the store: it
calls the endpoints of :mod:`propulse.api.watcher` over ``http://127.0.0.1:8000`` and parses
the envelope into the domain's :class:`WatcherRun` and :class:`WatcherState`.
"""

from datetime import date
from typing import Final

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from propulse.api.common import CLIENT_HEADER, CLIENT_VALUE
from propulse.api.cv_client import BAD_RESPONSE, CONNECT_TIMEOUT_SECONDS, TIMED_OUT, UNREACHABLE
from propulse.api.offer_client import OfferApiError
from propulse.api.server import APP_URL
from propulse.api.watcher import SINCE_PARAM, WATCHER_PATH, WATCHER_RUN_PATH
from propulse.domain.watcher import WatcherRun, WatcherState

RUN_READ_TIMEOUT_SECONDS: Final = 300.0
"""A run reads the mailbox and stores every card; the scoring happens afterwards."""
REMEDY_KEY: Final = "remedy"
_UNREACHABLE_MESSAGE: Final = (
    f"ProPulse did not answer on {APP_URL}: start it with `uv run python -m companion start`"
)
_TIMEOUT_MESSAGE: Final = (
    "ProPulse did not answer in time: the run may still be going in the app; check "
    "`uv run python -m companion watch status` rather than running it again"
)
_BAD_RESPONSE_MESSAGE: Final = "ProPulse answered with something that is not a valid envelope"


class RunReport(BaseModel):
    """What ``POST /api/watcher/run`` answers: the run, and its remedy when it is not ``ok``."""

    model_config = ConfigDict(frozen=True)

    run: WatcherRun
    remedy: str | None


def _bad_response() -> OfferApiError:
    return OfferApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)


def _without_remedy(data: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in data.items() if key != REMEDY_KEY}


class WatchClient:
    """Calls the Watcher endpoints and returns validated domain models."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        """Bind the client; one on ``APP_URL`` by default, a test client in tests."""
        if client is None:
            timeout = httpx.Timeout(CONNECT_TIMEOUT_SECONDS, read=RUN_READ_TIMEOUT_SECONDS)
            client = httpx.Client(base_url=APP_URL, timeout=timeout)
        self._client = client

    def close(self) -> None:
        """Release the connections."""
        self._client.close()

    def run(self, since: date | None = None) -> RunReport:
        """``POST /api/watcher/run``, with ``?since=YYYY-MM-DD`` when ``since`` is given.

        Raises:
            OfferApiError: The app refused, could not be reached or answered no valid run.
        """
        params = None if since is None else {SINCE_PARAM: since.isoformat()}
        data = self._call("POST", WATCHER_RUN_PATH, params=params)
        if not isinstance(data, dict):
            raise _bad_response()
        remedy = data.get(REMEDY_KEY)
        if remedy is not None and not isinstance(remedy, str):
            raise _bad_response()
        try:
            run = WatcherRun.model_validate(_without_remedy(data))
        except ValidationError as err:
            raise _bad_response() from err
        return RunReport(run=run, remedy=remedy)

    def state(self) -> WatcherState:
        """``GET /api/watcher``.

        Raises:
            OfferApiError: The app refused, could not be reached or answered no valid state.
        """
        data = self._call("GET", WATCHER_PATH)
        if not isinstance(data, dict):
            raise _bad_response()
        last = data.get("last_run")
        if isinstance(last, dict):
            data = {**data, "last_run": _without_remedy(last)}
        try:
            return WatcherState.model_validate(data)
        except ValidationError as err:
            raise _bad_response() from err

    def _call(self, method: str, path: str, params: dict[str, str] | None = None) -> object:
        """Send one request and return the envelope's ``data``.

        Raises:
            OfferApiError: The app is unreachable, answered no envelope, or answered an error.
        """
        try:
            response = self._client.request(
                method, path, params=params, headers={CLIENT_HEADER: CLIENT_VALUE}
            )
        except httpx.TimeoutException as err:
            raise OfferApiError(TIMED_OUT, _TIMEOUT_MESSAGE) from err
        except httpx.HTTPError as err:
            raise OfferApiError(UNREACHABLE, _UNREACHABLE_MESSAGE) from err
        try:
            envelope = response.json()
        except ValueError as err:
            raise _bad_response() from err
        if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
            raise _bad_response()
        if envelope["ok"]:
            return envelope.get("data")
        error = envelope.get("error")
        if not isinstance(error, dict):
            raise _bad_response()
        raise OfferApiError(str(error.get("code", BAD_RESPONSE)), str(error.get("message", "")))
