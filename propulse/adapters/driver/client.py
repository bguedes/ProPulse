"""The container's client of the companion's form driver (AD-29, story 6.1).

:class:`CompanionFormDriver` POSTs a :class:`~propulse.domain.driver.FormRequest` or a
:class:`~propulse.domain.driver.FillPlan` as JSON to ``PROPULSE_COMPANION_URL`` +
``/ops/read_form`` or ``/ops/fill_form``, with ``Authorization: Bearer
<PROPULSE_COMPANION_TOKEN>``, through a fresh ``httpx.Client`` built with ``trust_env=False``
(no proxy, no ``.netrc``) that follows no redirect. Its timeout covers a page load plus a fill.

It never raises into a caller. With no URL or token, or a companion that does not answer, the
result is ``driver_unavailable`` with a remedy; a timeout, an answer that is not a valid
envelope, or a refusal, is ``failed``. The token never appears in a result or a log.
"""

from typing import Final

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from propulse.domain.driver import (
    COMPANION_REMEDY,
    DriverStatus,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
    request_host,
)

DRIVER_TIMEOUT_SECONDS: Final = 180.0
"""Long enough for the companion to load a page (30 s at most) and set every value."""
READ_FORM_PATH: Final = "/ops/read_form"
FILL_FORM_PATH: Final = "/ops/fill_form"
_UNREACHABLE: Final = (httpx.TransportError, httpx.InvalidURL, httpx.UnsupportedProtocol)
"""The companion cannot be reached; a timeout is handled before, as ``failed``."""


class CompanionFormDriver:
    """The :class:`~propulse.ports.form_driver.FormDriverPort` over the loopback protocol."""

    def __init__(
        self,
        url: str | None,
        token: SecretStr | None,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = DRIVER_TIMEOUT_SECONDS,
    ) -> None:
        """Point the client at the companion.

        Args:
            url: ``PROPULSE_COMPANION_URL``; ``None`` leaves every operation unavailable.
            token: ``PROPULSE_COMPANION_TOKEN``; ``None`` likewise.
            transport: The HTTP transport; the network by default, a mock in tests.
            timeout: Each request's timeout, in seconds.
        """
        self._url = (url or "").strip().rstrip("/")
        self._token = token
        self._transport = transport
        self._timeout = timeout

    def read_form(self, request: FormRequest) -> ObservedForm:
        """Ask the companion to read the form at ``request.url``.

        Args:
            request: The form's URL.

        Returns:
            The companion's answer, or ``driver_unavailable`` / ``failed`` from here.
        """
        host = request_host(request.url)
        answer = self._post(READ_FORM_PATH, request, ObservedForm)
        if isinstance(answer, ObservedForm):
            return answer
        remedy = COMPANION_REMEDY if answer is DriverStatus.DRIVER_UNAVAILABLE else None
        return ObservedForm(host=host, status=answer, remedy=remedy)

    def fill_form(self, plan: FillPlan) -> FillResult:
        """Ask the companion to fill the form at ``plan.url``.

        Args:
            plan: The form's URL and each control's value, by reference.

        Returns:
            The companion's answer, or ``driver_unavailable`` / ``failed`` from here.
        """
        host = request_host(plan.url)
        answer = self._post(FILL_FORM_PATH, plan, FillResult)
        if isinstance(answer, FillResult):
            return answer
        remedy = COMPANION_REMEDY if answer is DriverStatus.DRIVER_UNAVAILABLE else None
        return FillResult(host=host, status=answer, remedy=remedy)

    def _post[M: BaseModel](self, path: str, body: BaseModel, model: type[M]) -> M | DriverStatus:
        if not self._url or self._token is None or not self._token.get_secret_value():
            return DriverStatus.DRIVER_UNAVAILABLE
        headers = {"Authorization": f"Bearer {self._token.get_secret_value()}"}
        try:
            with httpx.Client(
                transport=self._transport,
                trust_env=False,
                follow_redirects=False,
                timeout=self._timeout,
            ) as client:
                response = client.post(f"{self._url}{path}", json=_payload(body), headers=headers)
        except httpx.TimeoutException:  # it answered too slowly: a window may be open
            return DriverStatus.FAILED
        except _UNREACHABLE:
            return DriverStatus.DRIVER_UNAVAILABLE
        except httpx.HTTPError:
            return DriverStatus.FAILED
        return _answer(response, model)


def _payload(body: BaseModel) -> dict[str, object]:
    """``body`` as JSON; a plan without a ``fill_ref`` does not send the field (story 9.6).

    A companion older than protocol 2 refuses unknown fields: leaving the unset reference out
    keeps such a companion filling, and the window is then only ever reported unknown.
    """
    payload: dict[str, object] = body.model_dump(mode="json")
    if isinstance(body, FillPlan) and body.fill_ref is None:
        payload.pop("fill_ref", None)
    return payload


def _answer[M: BaseModel](response: httpx.Response, model: type[M]) -> M | DriverStatus:
    """The envelope's data as ``model``, or ``failed`` for anything else."""
    if response.status_code != httpx.codes.OK:
        return DriverStatus.FAILED
    try:
        envelope = response.json()
    except ValueError:
        return DriverStatus.FAILED
    if not isinstance(envelope, dict) or envelope.get("ok") is not True:
        return DriverStatus.FAILED
    try:
        return model.model_validate(envelope.get("data"))
    except ValidationError:
        return DriverStatus.FAILED
