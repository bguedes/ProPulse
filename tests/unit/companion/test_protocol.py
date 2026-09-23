"""The loopback protocol: token first, then a closed set of named operations."""

import http.client
import json
import socket
from collections.abc import Iterator
from typing import Any

import pytest

from companion import protocol
from companion.protocol import LOOPBACK, OPERATIONS, CompanionServer, Operation

TOKEN = "minted-token-for-tests"


def _request(
    port: int, path: str, *, method: str = "GET", authorization: str | None = None
) -> tuple[int, dict[str, Any], http.client.HTTPResponse]:
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=5)
    headers = {} if authorization is None else {"Authorization": authorization}
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        body = json.loads(response.read())
        return response.status, body, response
    finally:
        connection.close()


class Spy:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> dict[str, object]:
        self.calls += 1
        return {"status": "running"}


@pytest.fixture
def spy() -> Spy:
    return Spy()


@pytest.fixture
def server(spy: Spy) -> Iterator[CompanionServer]:
    running = CompanionServer(TOKEN, {"status": Operation(method="GET", handler=spy)})
    running.start()
    yield running
    running.stop()


def test_binds_loopback_on_an_ephemeral_port(server: CompanionServer) -> None:
    assert server._server.server_address[0] == LOOPBACK
    assert server.port > 0


def test_request_without_token_is_401_and_runs_nothing(server: CompanionServer, spy: Spy) -> None:
    status, body, response = _request(server.port, "/ops/status")

    assert status == 401
    assert body == {
        "ok": False,
        "data": None,
        "error": {"code": "unauthorized", "message": "a valid bearer token is required"},
        "meta": {},
    }
    assert response.getheader("WWW-Authenticate") == "Bearer"
    assert spy.calls == 0


@pytest.mark.parametrize(
    "authorization",
    ["Bearer wrong-token", f"Basic {TOKEN}", TOKEN, "Bearer ", f"Bearer {TOKEN}x"],
)
def test_wrong_token_is_401(server: CompanionServer, spy: Spy, authorization: str) -> None:
    status, body, _ = _request(server.port, "/ops/status", authorization=authorization)

    assert status == 401
    assert body["ok"] is False
    assert spy.calls == 0


def test_valid_token_gets_status(server: CompanionServer, spy: Spy) -> None:
    status, body, _ = _request(server.port, "/ops/status", authorization=f"Bearer {TOKEN}")

    assert status == 200
    assert body == {
        "ok": True,
        "data": {"status": "running"},
        "error": None,
        "meta": {"operation": "status"},
    }
    assert spy.calls == 1


@pytest.mark.parametrize("path", ["/ops/execute", "/ops/", "/status", "/ops/status/extra"])
def test_unknown_operation_is_404(server: CompanionServer, path: str) -> None:
    status, body, _ = _request(server.port, path, authorization=f"Bearer {TOKEN}")

    assert status == 404
    assert body["ok"] is False
    assert body["error"]["code"] == "unknown_operation"


def test_unknown_operation_without_token_is_401_not_404(server: CompanionServer) -> None:
    status, _, _ = _request(server.port, "/ops/execute")

    assert status == 401


def test_wrong_method_is_405(server: CompanionServer, spy: Spy) -> None:
    status, body, _ = _request(
        server.port, "/ops/status", method="POST", authorization=f"Bearer {TOKEN}"
    )

    assert status == 405
    assert body["error"]["code"] == "method_not_allowed"
    assert spy.calls == 0


def test_registry_is_closed_and_ships_status_only() -> None:
    assert set(OPERATIONS) == {"status"}
    assert OPERATIONS["status"].handler() == {"status": "running"}
    with pytest.raises(TypeError):
        OPERATIONS["execute"] = OPERATIONS["status"]  # type: ignore[index]


def test_default_registry_serves_status() -> None:
    running = CompanionServer(TOKEN)
    running.start()
    try:
        status, body, _ = _request(running.port, "/ops/status", authorization=f"Bearer {TOKEN}")
    finally:
        running.stop()

    assert (status, body["data"]) == (200, {"status": "running"})


def test_stop_releases_the_port(server: CompanionServer) -> None:
    port = server.port
    server.stop()

    with pytest.raises(OSError):
        _request(port, "/ops/status", authorization=f"Bearer {TOKEN}")


def test_stop_without_start_is_safe() -> None:
    CompanionServer(TOKEN).stop()


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH"])
def test_other_methods_are_token_checked_first(
    server: CompanionServer, spy: Spy, method: str
) -> None:
    status, body, _ = _request(server.port, "/ops/status", method=method)

    assert status == 401
    assert body["error"]["code"] == "unauthorized"
    assert spy.calls == 0


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH"])
def test_other_methods_with_token_are_405(server: CompanionServer, spy: Spy, method: str) -> None:
    status, body, _ = _request(
        server.port, "/ops/status", method=method, authorization=f"Bearer {TOKEN}"
    )

    assert status == 405
    assert body["error"]["code"] == "method_not_allowed"
    assert spy.calls == 0


def test_head_is_token_checked_and_has_no_body(server: CompanionServer, spy: Spy) -> None:
    connection = http.client.HTTPConnection(LOOPBACK, server.port, timeout=5)
    try:
        connection.request("HEAD", "/ops/status")
        response = connection.getresponse()
        assert response.status == 401
        assert response.read() == b""
    finally:
        connection.close()
    assert spy.calls == 0


def test_raising_operation_is_500_without_detail(capsys: pytest.CaptureFixture[str]) -> None:
    def explode() -> dict[str, object]:
        raise RuntimeError("secret-detail")

    running = CompanionServer(TOKEN, {"status": Operation(method="GET", handler=explode)})
    running.start()
    try:
        status, body, _ = _request(running.port, "/ops/status", authorization=f"Bearer {TOKEN}")
    finally:
        running.stop()

    assert status == 500
    assert body == {
        "ok": False,
        "data": None,
        "error": {"code": "internal_error", "message": "the operation failed"},
        "meta": {},
    }
    captured = capsys.readouterr()
    assert "secret-detail" not in captured.err + captured.out
    assert "Traceback" not in captured.err


def test_silent_client_is_dropped_after_the_request_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(protocol, "REQUEST_TIMEOUT_SECONDS", 0.2)
    running = CompanionServer(TOKEN)
    running.start()
    try:
        with socket.create_connection((LOOPBACK, running.port), timeout=5) as client:
            assert client.recv(1) == b""
    finally:
        running.stop()


def test_handler_timeout_is_the_named_constant() -> None:
    running = CompanionServer(TOKEN)
    try:
        assert running._server.RequestHandlerClass.timeout == protocol.REQUEST_TIMEOUT_SECONDS
    finally:
        running.stop()
