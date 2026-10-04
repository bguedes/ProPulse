"""The container's client of the companion's form driver: one POST, the token, no surprises."""

import json

import httpx
import pytest
from pydantic import SecretStr

from propulse.adapters.driver import DRIVER_TIMEOUT_SECONDS, CompanionFormDriver
from propulse.domain.driver import (
    COMPANION_REMEDY,
    ControlKind,
    DriverStatus,
    FillEntry,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
)

URL = "http://host.docker.internal:50123"
TOKEN = SecretStr("per-start-token-for-tests")
REQUEST = FormRequest(url="https://boards.greenhouse.io/acme/jobs/1")
PLAN = FillPlan(
    url="https://boards.greenhouse.io/acme/jobs/1",
    entries=(
        FillEntry(
            reference="input|id|email",
            label="Email",
            kind=ControlKind.EMAIL,
            value="TYPED-VALUE-c0ffee",
        ),
    ),
)


def _envelope(data: object, *, ok: bool = True) -> dict[str, object]:
    return {"ok": ok, "data": data, "error": None, "meta": {}}


def _client(handler: httpx.MockTransport) -> CompanionFormDriver:
    return CompanionFormDriver(URL, TOKEN, transport=handler)


def test_read_form_posts_the_request_with_the_token_and_returns_the_answer() -> None:
    seen: list[httpx.Request] = []
    form = ObservedForm(host="boards.greenhouse.io", status=DriverStatus.HOST_REFUSED)

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_envelope(form.model_dump(mode="json")))

    result = _client(httpx.MockTransport(answer)).read_form(REQUEST)

    assert result == form
    [request] = seen
    assert request.method == "POST"
    assert str(request.url) == f"{URL}/ops/read_form"
    assert request.headers["Authorization"] == f"Bearer {TOKEN.get_secret_value()}"
    assert json.loads(request.content) == {"url": REQUEST.url}


def test_fill_form_posts_the_plan_and_returns_the_result() -> None:
    seen: list[httpx.Request] = []
    filled = FillResult(host="boards.greenhouse.io", status=DriverStatus.OK)

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_envelope(filled.model_dump(mode="json")))

    result = _client(httpx.MockTransport(answer)).fill_form(PLAN)

    assert result == filled
    assert str(seen[0].url) == f"{URL}/ops/fill_form"
    assert FillPlan.model_validate_json(seen[0].content) == PLAN


@pytest.mark.parametrize(
    ("url", "token"),
    [(None, TOKEN), ("", TOKEN), (URL, None), (URL, SecretStr("")), ("  ", TOKEN)],
)
def test_without_a_url_or_a_token_the_driver_is_unavailable_and_nothing_is_sent(
    url: str | None, token: SecretStr | None
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent")

    client = CompanionFormDriver(url, token, transport=httpx.MockTransport(refuse))

    read = client.read_form(REQUEST)
    fill = client.fill_form(PLAN)

    assert read.status is fill.status is DriverStatus.DRIVER_UNAVAILABLE
    assert read.remedy == fill.remedy == COMPANION_REMEDY
    assert read.host == fill.host == "boards.greenhouse.io"


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.InvalidURL("x")])
def test_an_unreachable_companion_is_driver_unavailable(error: Exception) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error

    result = _client(httpx.MockTransport(fail)).fill_form(PLAN)

    assert result.status is DriverStatus.DRIVER_UNAVAILABLE


@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), httpx.ConnectTimeout("slow")])
def test_a_timeout_is_failed_not_unavailable(error: Exception) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error

    result = _client(httpx.MockTransport(fail)).fill_form(PLAN)

    assert result.status is DriverStatus.FAILED
    assert result.remedy is None


def test_another_http_error_is_failed() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError("garbled")

    assert _client(httpx.MockTransport(fail)).read_form(REQUEST).status is DriverStatus.FAILED


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401, json=_envelope(None, ok=False)),
        httpx.Response(302, headers={"Location": "https://elsewhere.invalid/"}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json=[1, 2]),
        httpx.Response(200, json=_envelope(None, ok=False)),
        httpx.Response(200, json=_envelope({"host": "x", "status": "submitted"})),
    ],
)
def test_any_other_answer_is_failed_and_no_redirect_is_followed(response: httpx.Response) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response

    result = _client(httpx.MockTransport(answer)).read_form(REQUEST)

    assert result.status is DriverStatus.FAILED
    assert result.remedy is None
    assert len(seen) == 1


def test_the_client_trusts_no_proxy_follows_no_redirect_and_waits_for_a_fill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kwargs_seen: list[dict[str, object]] = []

    class RecordingClient(httpx.Client):
        def __init__(self, **kwargs: object) -> None:
            kwargs_seen.append(kwargs)
            super().__init__(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:9")
    form = ObservedForm(host="x", status=DriverStatus.OK)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=_envelope(form.model_dump(mode="json")))
    )

    _client(transport).read_form(REQUEST)

    [kwargs] = kwargs_seen
    assert kwargs["trust_env"] is False
    assert kwargs["follow_redirects"] is False
    assert kwargs["timeout"] == DRIVER_TIMEOUT_SECONDS >= 60


def test_the_token_never_appears_in_a_result() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    result = _client(httpx.MockTransport(fail)).fill_form(PLAN)

    assert TOKEN.get_secret_value() not in result.model_dump_json()
    assert TOKEN.get_secret_value() not in repr(_client(httpx.MockTransport(fail)).__dict__)
