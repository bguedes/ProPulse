"""The loopback protocol: token first, then a closed set of named operations."""

import http.client
import json
import socket
from collections.abc import Iterator
from typing import Any

import pytest

from companion import protocol
from companion.protocol import LOOPBACK, OPERATIONS, CompanionServer, Operation, operations
from propulse.domain.driver import (
    COMPANION_REMEDY,
    DriverStatus,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
    SubmitControl,
    SubmitKind,
)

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

    def __call__(self, body: dict[str, object]) -> dict[str, object]:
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


def test_registry_is_closed_to_status_and_the_two_driver_operations() -> None:
    assert set(OPERATIONS) == {"status", "read_form", "fill_form"}
    assert {name: op.method for name, op in OPERATIONS.items()} == {
        "status": "GET",
        "read_form": "POST",
        "fill_form": "POST",
    }
    assert OPERATIONS["status"].handler({}) == {
        "status": "running",
        "protocol": 2,
        "handed_over": [],
    }
    with pytest.raises(TypeError):
        OPERATIONS["execute"] = OPERATIONS["status"]  # type: ignore[index]


def test_default_registry_serves_status() -> None:
    running = CompanionServer(TOKEN)
    running.start()
    try:
        status, body, _ = _request(running.port, "/ops/status", authorization=f"Bearer {TOKEN}")
    finally:
        running.stop()

    assert (status, body["data"]) == (200, {"status": "running", "protocol": 2, "handed_over": []})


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
    def explode(body: dict[str, object]) -> dict[str, object]:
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


# --------------------------------------------------------------------------- the driver operations


class RecordingDriver:
    """A driver double: records each call and answers ``ok``."""

    def __init__(self) -> None:
        self.calls: list[object] = []

    def read_form(self, request: FormRequest) -> ObservedForm:
        self.calls.append(request)
        return ObservedForm(
            host="127.0.0.1",
            status=DriverStatus.OK,
            submit_controls=(SubmitControl(label="Apply", kind=SubmitKind.BUTTON),),
        )

    def fill_form(self, plan: FillPlan) -> FillResult:
        self.calls.append(plan)
        return FillResult(host="127.0.0.1", status=DriverStatus.OK)


@pytest.fixture
def driver() -> RecordingDriver:
    return RecordingDriver()


@pytest.fixture
def driven(driver: RecordingDriver) -> Iterator[CompanionServer]:
    running = CompanionServer(TOKEN, operations(driver))
    running.start()
    yield running
    running.stop()


def _post(
    port: int, name: str, body: bytes, *, token: str | None = TOKEN, length: str | None = None
) -> tuple[int, dict[str, Any]]:
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=5)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    try:
        connection.putrequest("POST", f"/ops/{name}")
        for key, value in headers.items():
            connection.putheader(key, value)
        if length != "omit":
            connection.putheader("Content-Length", length or str(len(body)))
        connection.endheaders(body if length != "omit" else None)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


FORM = json.dumps({"url": "http://127.0.0.1:9/form.html"}).encode()
PLAN = json.dumps(
    {
        "url": "http://127.0.0.1:9/form.html",
        "entries": [{"reference": "input|id|a", "label": "A", "kind": "text", "value": "v"}],
    }
).encode()


def test_read_form_validates_the_body_and_answers_the_drivers_form(
    driven: CompanionServer, driver: RecordingDriver
) -> None:
    status, body = _post(driven.port, "read_form", FORM)

    assert status == 200
    assert body["meta"] == {"operation": "read_form"}
    assert ObservedForm.model_validate(body["data"]).submit_controls[0].touched is False
    assert driver.calls == [FormRequest(url="http://127.0.0.1:9/form.html")]


def test_fill_form_validates_the_plan_and_answers_the_drivers_result(
    driven: CompanionServer, driver: RecordingDriver
) -> None:
    status, body = _post(driven.port, "fill_form", PLAN)

    assert status == 200
    assert FillResult.model_validate(body["data"]).status is DriverStatus.OK
    assert isinstance(driver.calls[0], FillPlan)


@pytest.mark.parametrize("name", ["read_form", "fill_form"])
def test_driver_operations_without_the_token_never_reach_the_driver(
    driven: CompanionServer, driver: RecordingDriver, name: str
) -> None:
    status, body = _post(driven.port, name, FORM, token=None)
    wrong, _ = _post(driven.port, name, FORM, token="wrong")

    assert (status, wrong) == (401, 401)
    assert body["error"]["code"] == "unauthorized"
    assert driver.calls == []


@pytest.mark.parametrize("name", ["read_form", "fill_form"])
def test_driver_operations_answer_post_only(
    driven: CompanionServer, driver: RecordingDriver, name: str
) -> None:
    status, body, _ = _request(driven.port, f"/ops/{name}", authorization=f"Bearer {TOKEN}")

    assert status == 405
    assert body["error"]["code"] == "method_not_allowed"
    assert driver.calls == []


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not json",
        b"[1, 2]",
        b'{"url": "file:///etc/passwd"}',
        b'{"url": "http://127.0.0.1/x", "submit": true}',
        b'{"url": "javascript:alert(1)"}',
        b"\xff\xfe",
    ],
)
def test_an_invalid_body_is_refused_by_name_and_never_reaches_the_driver(
    driven: CompanionServer, driver: RecordingDriver, payload: bytes
) -> None:
    status, body = _post(driven.port, "read_form", payload)

    assert status == 400
    assert body == {
        "ok": False,
        "data": None,
        "error": {
            "code": "body_invalid",
            "message": "the request body is not the JSON object this operation takes",
        },
        "meta": {},
    }
    assert driver.calls == []


@pytest.mark.parametrize("length", ["omit", "abc", "²"])  # superscript two: not ASCII
def test_a_body_without_a_valid_length_is_invalid(
    driven: CompanionServer, driver: RecordingDriver, length: str
) -> None:
    status, body = _post(driven.port, "fill_form", PLAN, length=length)

    assert status == 400
    assert body["error"]["code"] == "body_invalid"
    assert driver.calls == []


def test_an_oversized_body_is_refused_unread(
    driven: CompanionServer, driver: RecordingDriver
) -> None:
    status, body = _post(driven.port, "fill_form", b"{}", length=str(protocol.MAX_BODY_BYTES + 1))

    assert status == 413
    assert body["error"]["code"] == "body_too_large"
    assert driver.calls == []


def test_a_plan_that_echoes_its_value_in_a_validation_error_leaks_nothing(
    driven: CompanionServer,
) -> None:
    secret = "TYPED-SECRET-91c2"  # pragma: allowlist secret
    payload = json.dumps({"url": "http://127.0.0.1/x", "entries": [{"value": secret}]}).encode()

    status, body = _post(driven.port, "fill_form", payload)

    assert status == 400
    assert secret not in json.dumps(body)


def test_the_default_registry_answers_driver_unavailable_without_opening_anything() -> None:
    running = CompanionServer(TOKEN)
    running.start()
    try:
        _, read = _post(running.port, "read_form", FORM)
        _, fill = _post(running.port, "fill_form", PLAN)
    finally:
        running.stop()

    assert read["data"]["status"] == fill["data"]["status"] == "driver_unavailable"
    assert read["data"]["host"] == "127.0.0.1"
    assert read["data"]["remedy"] == COMPANION_REMEDY
