"""The HTTP client the ``cv`` command uses to reach the serving app's CV endpoints (AD-13).

The serving process is the only writer, so ``python -m propulse.main cv ...``, run inside the
container, never opens the store: it calls the endpoints of :mod:`propulse.api.cv` over
``http://127.0.0.1:8000`` and parses the envelope into the domain models.
"""

import math
from collections.abc import Callable
from typing import Any, Final, NoReturn
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import TypeAdapter, ValidationError

from propulse.api.common import CLIENT_HEADER, CLIENT_VALUE
from propulse.api.cv import (
    CLAIMS_PATH,
    CONFIRM_PATH,
    DRAFT_PATH,
    IMPORT_PATH,
    REQUIRED_PATH,
)
from propulse.api.server import APP_URL
from propulse.config.models import ImportBudgetError
from propulse.domain.claims import ClaimStatus
from propulse.domain.inputs import ConfirmResult, DraftStarted
from propulse.pipeline.cv_import import IMPORT_CALLS

READ_TIMEOUT_SECONDS: Final = 900.0
"""The read budget of every call but the import, whose budget follows the model row."""
IMPORT_MARGIN_SECONDS: Final = 60.0
"""What the server may need beyond its gateway calls: extraction, checks, the response."""
MAX_IMPORT_READ_TIMEOUT_SECONDS: Final = 6 * 60 * 60.0
"""The longest the CLI waits for an import, whatever the row says; well under socket limits.

A ``CV_IMPORTER`` chain whose budget exceeds it makes the CLI stop waiting before the server
does: the import keeps running, and the timeout message says so.
"""
CONNECT_TIMEOUT_SECONDS: Final = 30.0
UNREACHABLE: Final = "app_unreachable"
TIMED_OUT: Final = "app_timeout"
BAD_RESPONSE: Final = "bad_response"
_UNREACHABLE_MESSAGE: Final = (
    f"ProPulse did not answer on {APP_URL}: start it with `uv run python -m companion start`"
)
_TIMEOUT_MESSAGE: Final = (
    "ProPulse did not answer in time: the import is still running; wait, then run `cv import` again"
)
_DISCARD_TIMEOUT: Final = (
    "ProPulse did not answer in time: the draft was not discarded; it expires within 15 minutes"
)
_CONFIRM_TIMEOUT: Final = (
    "ProPulse did not answer in time: the CV may not be saved; run `cv claims` to check, then "
    "run `cv import` again if needed"
)
_OTHER_TIMEOUT: Final = "ProPulse did not answer in time: run the command again"
_BAD_RESPONSE_MESSAGE: Final = "ProPulse answered with something that is not a valid envelope"
_CLAIMS: Final = TypeAdapter(list[ClaimStatus])


def import_read_timeout(call_budget_s: float) -> float:
    """The read timeout of ``POST /api/cv/import``: both gateway calls, plus a margin.

    Args:
        call_budget_s: The budget of one gateway call, from :func:`cv_import_budget`.

    Returns:
        ``2 × call_budget_s + 60``, in seconds, so the client does not give up before the
        server, capped at :data:`MAX_IMPORT_READ_TIMEOUT_SECONDS`: past that ceiling the
        client stops waiting while the server's import may still be running.

    Raises:
        ImportBudgetError: The timeout is not a positive finite number.
    """
    timeout = IMPORT_CALLS * call_budget_s + IMPORT_MARGIN_SECONDS
    if not (math.isfinite(timeout) and timeout > 0):
        raise ImportBudgetError(
            "the CV import read timeout is not a positive finite number of seconds: lower "
            "timeout_s or max_retries for CV_IMPORTER in models.toml"
        )
    return min(timeout, MAX_IMPORT_READ_TIMEOUT_SECONDS)


class CvApiError(Exception):
    """The app refused the request, or could not be reached.

    Attributes:
        code: The envelope's error code, ``app_unreachable``, ``app_timeout`` or
            ``bad_response``.
        message: The displayable message.
        detail: The offending strings of ``cv_not_faithful``; empty otherwise.
    """

    def __init__(self, code: str, message: str, detail: tuple[str, ...] = ()) -> None:
        """Build the error from the envelope's fields."""
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.detail = detail


class CvClient:
    """Calls the four CV endpoints and returns validated domain models."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        """Bind the client.

        Args:
            client: The HTTP client; one on ``APP_URL`` by default, a test client in tests.
        """
        if client is None:
            timeout = httpx.Timeout(CONNECT_TIMEOUT_SECONDS, read=READ_TIMEOUT_SECONDS)
            client = httpx.Client(base_url=APP_URL, timeout=timeout)
        self._client = client

    def close(self) -> None:
        """Release the connections."""
        self._client.close()

    def start_import(self, read_timeout_s: float) -> DraftStarted:
        """``POST /api/cv/import``.

        Args:
            read_timeout_s: How long to wait for the answer; see :func:`import_read_timeout`.
        """
        timeout = httpx.Timeout(CONNECT_TIMEOUT_SECONDS, read=read_timeout_s)
        data = self._call("POST", IMPORT_PATH, timeout=timeout, timed_out=_TIMEOUT_MESSAGE)
        return self._parse(lambda: DraftStarted.model_validate(data))

    def discard(self, draft_id: UUID) -> None:
        """``DELETE /api/cv/import/{draft_id}``."""
        self._call("DELETE", DRAFT_PATH.format(draft_id=draft_id), timed_out=_DISCARD_TIMEOUT)

    def confirm(self, draft_id: UUID) -> ConfirmResult:
        """``POST /api/cv/import/{draft_id}/confirm``."""
        data = self._call(
            "POST", CONFIRM_PATH.format(draft_id=draft_id), timed_out=_CONFIRM_TIMEOUT
        )
        return self._parse(lambda: ConfirmResult.model_validate(data))

    def claims(self) -> list[ClaimStatus]:
        """``GET /api/cv/claims``."""
        data = self._call("GET", CLAIMS_PATH)
        return self._parse(lambda: _CLAIMS.validate_python(data))

    def set_required(self, fingerprint: str, required: bool) -> ClaimStatus:
        """``PUT /api/cv/claims/{fingerprint}/required``."""
        path = REQUIRED_PATH.format(fingerprint=quote(fingerprint, safe=""))
        data = self._call("PUT", path, body={"required": required})
        return self._parse(lambda: ClaimStatus.model_validate(data))

    def _call(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: httpx.Timeout | None = None,
        timed_out: str = _OTHER_TIMEOUT,
    ) -> object:
        """Send one request and return the envelope's ``data``.

        Args:
            method: The HTTP method.
            path: The route.
            body: The JSON body, if any.
            timeout: This call's timeout; the client's by default.
            timed_out: The message of this call's ``app_timeout``.

        Raises:
            CvApiError: The app is unreachable, answered no envelope, or answered an error.
        """
        try:
            response = self._client.request(
                method,
                path,
                json=body,
                headers={CLIENT_HEADER: CLIENT_VALUE},
                timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
            )
        except httpx.TimeoutException as err:
            raise CvApiError(TIMED_OUT, timed_out) from err
        except httpx.HTTPError as err:
            raise CvApiError(UNREACHABLE, _UNREACHABLE_MESSAGE) from err
        try:
            envelope = response.json()
        except ValueError as err:
            raise CvApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE) from err
        if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
            raise CvApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
        if envelope["ok"]:
            return envelope.get("data")
        _raise_error(envelope.get("error"))

    @staticmethod
    def _parse[T](build: Callable[[], T]) -> T:
        try:
            return build()
        except ValidationError as err:
            raise CvApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE) from err


def _raise_error(error: object) -> NoReturn:
    """Raise the envelope's error as a :class:`CvApiError`."""
    if not isinstance(error, dict):
        raise CvApiError(BAD_RESPONSE, _BAD_RESPONSE_MESSAGE)
    detail = error.get("detail")
    strings = tuple(str(item) for item in detail) if isinstance(detail, list) else ()
    raise CvApiError(str(error.get("code", BAD_RESPONSE)), str(error.get("message", "")), strings)
