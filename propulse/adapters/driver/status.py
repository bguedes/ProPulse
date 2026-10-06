"""The container's read of the companion's ``status`` (story 9.6, AD-29).

:class:`CompanionStatusClient` GETs ``PROPULSE_COMPANION_URL`` + ``/ops/status`` with
``Authorization: Bearer <PROPULSE_COMPANION_TOKEN>``, through a fresh ``httpx.Client`` built
with ``trust_env=False`` (no proxy, no ``.netrc``) that follows no redirect, under a short
timeout: the Brief's read waits on it. It never raises: no URL or token, a companion that does
not answer, a timeout or an answer that is not a valid envelope is ``None``. The token never
appears in a result or a log.
"""

from typing import Final

import httpx
from pydantic import SecretStr, ValidationError

from propulse.domain.driver import CompanionStatus
from propulse.ports.handovers import HandoverStatusPort

STATUS_PATH: Final = "/ops/status"
STATUS_TIMEOUT_SECONDS: Final = 2.0
"""The bound on one status read: the companion answers from memory, at once."""


class CompanionStatusClient:
    """The :class:`~propulse.ports.handovers.HandoverStatusPort` over the loopback protocol."""

    def __init__(
        self,
        url: str | None,
        token: SecretStr | None,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = STATUS_TIMEOUT_SECONDS,
    ) -> None:
        """Point the client at the companion.

        Args:
            url: ``PROPULSE_COMPANION_URL``; ``None`` leaves the status unread.
            token: ``PROPULSE_COMPANION_TOKEN``; ``None`` likewise.
            transport: The HTTP transport; the network by default, a mock in tests.
            timeout: The request's timeout, in seconds.
        """
        self._url = (url or "").strip().rstrip("/")
        self._token = token
        self._transport = transport
        self._timeout = timeout

    def report(self) -> CompanionStatus | None:
        """The companion's status, or ``None`` when it cannot be read; see the port."""
        if not self._url or self._token is None or not self._token.get_secret_value():
            return None
        headers = {"Authorization": f"Bearer {self._token.get_secret_value()}"}
        try:
            with httpx.Client(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=self._timeout,
            ) as client:
                response = client.get(f"{self._url}{STATUS_PATH}", headers=headers)
        except httpx.HTTPError:
            return None
        return _status(response)


def _status(response: httpx.Response) -> CompanionStatus | None:
    if response.status_code != httpx.codes.OK:
        return None
    try:
        envelope = response.json()
    except ValueError:
        return None
    if not isinstance(envelope, dict) or envelope.get("ok") is not True:
        return None
    try:
        return CompanionStatus.model_validate(envelope.get("data"))
    except ValidationError:
        return None


# mypy --strict checks here that the client satisfies the port.
_STATUS_PORT: Final[type[HandoverStatusPort]] = CompanionStatusClient
