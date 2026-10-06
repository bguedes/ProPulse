"""Story 9.6: the container's read of the companion's ``status``; it never raises."""

from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from propulse.adapters.driver import CompanionStatusClient
from propulse.adapters.driver.status import STATUS_PATH, STATUS_TIMEOUT_SECONDS
from propulse.domain.driver import WindowState
from propulse.domain.sent_question import window_state

URL = "http://127.0.0.1:41234"
TOKEN = SecretStr("token-for-status-tests")
WINDOW = {"fill_ref": "ab12", "state": "open"}


def _client(handler: Any) -> CompanionStatusClient:  # noqa: ANN401 - a transport handler
    return CompanionStatusClient(URL, TOKEN, transport=httpx.MockTransport(handler))


def test_it_gets_the_status_with_the_bearer_token_and_reads_the_windows() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        data = {"status": "running", "protocol": 2, "handed_over": [WINDOW]}
        return httpx.Response(200, json={"ok": True, "data": data, "error": None, "meta": {}})

    report = _client(handler).report()

    [request] = seen
    assert (request.method, request.url.path) == ("GET", STATUS_PATH)
    assert request.headers["Authorization"] == f"Bearer {TOKEN.get_secret_value()}"
    assert report is not None
    assert report.reports_windows is True
    window = report.window("ab12")
    assert window is not None and window.state is WindowState.OPEN
    assert STATUS_TIMEOUT_SECONDS <= 2.0  # the Brief's read waits on it


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(401, json={"ok": False}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json=["not", "an", "envelope"]),
        httpx.Response(200, json={"ok": False, "data": None}),
        httpx.Response(200, json={"ok": True, "data": {"status": "stopped"}}),
        httpx.Response(200, json={"ok": True, "data": {"handed_over": [{"fill_ref": "../x"}]}}),
    ],
)
def test_anything_but_a_valid_status_is_unread(answer: httpx.Response) -> None:
    assert _client(lambda request: answer).report() is None


def test_an_unreachable_or_slow_companion_is_unread() -> None:
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert _client(unreachable).report() is None
    assert _client(slow).report() is None


def test_without_a_url_or_a_token_nothing_is_sent() -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing is sent")

    transport = httpx.MockTransport(never)
    assert CompanionStatusClient(None, TOKEN, transport=transport).report() is None
    assert CompanionStatusClient(URL, None, transport=transport).report() is None
    assert CompanionStatusClient(URL, SecretStr(""), transport=transport).report() is None


def test_an_older_companion_is_read_as_reporting_no_window() -> None:
    def old(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "data": {"status": "running"}})

    report = _client(old).report()

    assert report is not None and report.reports_windows is False
    assert window_state(report, "ab12") is WindowState.UNKNOWN  # never closed


def test_a_reply_carrying_more_than_the_reference_and_the_state_is_unread() -> None:
    window = {**WINDOW, "host": "jobs.lever.co"}

    def chatty(request: httpx.Request) -> httpx.Response:
        data = {"status": "running", "protocol": 2, "handed_over": [window]}
        return httpx.Response(200, json={"ok": True, "data": data})

    assert _client(chatty).report() is None
