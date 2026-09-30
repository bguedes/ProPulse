"""The gate app: the page, the report, the health check and the 503 guard."""

import re
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from propulse.api.app import (
    GATE_PAGE_CONTENT_SECURITY_POLICY,
    GATE_TTL_SECONDS,
    PRECONDITIONS_FAILED,
    CachedGate,
    create_app,
)
from propulse.api.gate import ServeMode
from propulse.api.gate_page import RELOAD_NOTE, RESTART_NOTE, render_gate_page
from propulse.api.server import APP_URL, PORT
from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    evaluate,
)
from tests.fixtures.cv.fakes import Clock

PASS, FAIL = CheckOutcome.PASS, CheckOutcome.FAIL


def _report(*outcomes: CheckOutcome, resolved: str = "value") -> GateReport:
    def check(item: Precondition, outcome: CheckOutcome) -> CheckResult:
        return CheckResult(
            precondition=item,
            outcome=outcome,
            resolved=f"{item.value}:{resolved}",
            remedy=f"fix {item.value}" if outcome is FAIL else None,
        )

    checks = {
        item: (lambda item=item, outcome=outcome: check(item, outcome))
        for item, outcome in zip(ORDER, outcomes, strict=True)
    }
    return evaluate(checks)


GREEN = _report(PASS, PASS, PASS)
INFERENCE_DOWN = _report(PASS, FAIL, PASS)


class Gate:
    """A gate whose next reports are scripted; the last one repeats."""

    def __init__(self, *reports: GateReport) -> None:
        self.reports = list(reports)
        self.calls = 0

    def __call__(self) -> GateReport:
        self.calls += 1
        return self.reports.pop(0) if len(self.reports) > 1 else self.reports[0]


def _client(gate: Gate) -> Iterator[TestClient]:
    app: FastAPI = create_app(gate, ttl=0)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def blocked_client() -> Iterator[TestClient]:
    yield from _client(Gate(INFERENCE_DOWN))


@pytest.fixture
def green_client() -> Iterator[TestClient]:
    yield from _client(Gate(GREEN))


def test_the_page_lists_every_check_with_a_503_until_green(blocked_client: TestClient) -> None:
    response = blocked_client.get("/")

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    body = response.text
    for name in ("keychain", "cv_location", "local_inference"):
        assert f"<td>{name}</td>" in body
    assert "<td>fail</td>" in body
    assert "<td>blocked</td>" in body
    assert "local_inference:value" in body
    assert "fix local_inference" in body
    assert RELOAD_NOTE in body


def test_the_page_says_ready_when_green(green_client: TestClient) -> None:
    response = green_client.get("/")

    assert response.status_code == 200
    assert "ProPulse is ready" in response.text


def test_the_page_carries_no_script_and_no_external_asset() -> None:
    for report in (GREEN, INFERENCE_DOWN):
        page = render_gate_page(report).lower()
        assert "<script" not in page
        assert "<link" not in page
        assert "src=" not in page
        assert re.search(r"https?://", page) is None


def test_every_value_is_html_escaped() -> None:
    hostile = '<script>alert("x")</script>&'
    page = render_gate_page(_report(PASS, FAIL, PASS, resolved=hostile))

    assert "<script>" not in page
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;&amp;" in page


def test_the_gate_report_uses_the_envelope(blocked_client: TestClient) -> None:
    response = blocked_client.get("/api/gate")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"ok", "data", "error", "meta"}
    assert body["ok"] is True
    assert body["error"] is None
    assert body["data"]["green"] is False
    checks = body["data"]["checks"]
    assert [check["precondition"] for check in checks] == [item.value for item in ORDER]
    assert [check["outcome"] for check in checks] == ["pass", "fail", "blocked"]
    assert checks[1]["remedy"] == "fix local_inference"


def test_health_is_503_with_the_code_until_green(blocked_client: TestClient) -> None:
    response = blocked_client.get("/api/health")

    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert body["data"] is None
    assert body["error"]["code"] == PRECONDITIONS_FAILED == "preconditions_failed"


def test_health_is_200_once_green(green_client: TestClient) -> None:
    response = green_client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["ok"] is True


@pytest.mark.parametrize("path", ["/api/applications", "/api/audit", "/api/gate/extra", "/api/"])
def test_every_other_api_route_is_503_until_green(blocked_client: TestClient, path: str) -> None:
    for method in ("GET", "POST", "DELETE"):
        response = blocked_client.request(method, path)

        assert response.status_code == 503
        assert response.json()["error"]["code"] == PRECONDITIONS_FAILED


def test_once_green_other_api_routes_are_no_longer_guarded(green_client: TestClient) -> None:
    assert green_client.get("/api/applications").status_code == 404


def test_each_page_or_status_request_reruns_the_gate() -> None:
    gate = Gate(INFERENCE_DOWN, GREEN)
    with TestClient(create_app(gate, ttl=0)) as client:
        assert client.get("/").status_code == 503
        assert client.get("/").status_code == 200
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/gate").json()["data"]["green"] is True

    assert gate.calls == 4


def test_the_guard_follows_a_green_to_red_transition() -> None:
    gate = Gate(GREEN, INFERENCE_DOWN)
    with TestClient(create_app(gate, ttl=0)) as client:
        assert client.get("/api/applications").status_code == 404
        assert client.get("/api/applications").status_code == 503

    assert gate.calls == 2


def test_a_non_api_route_is_gated_with_the_page(blocked_client: TestClient) -> None:
    response = blocked_client.get("/static/app.js")

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("text/html")
    assert "fix local_inference" in response.text


def test_a_non_api_route_passes_once_green(green_client: TestClient) -> None:
    assert green_client.get("/static/app.js").status_code == 404


@pytest.mark.parametrize(("path", "status"), [("/api/gate/", 200), ("/api/health/", 503)])
def test_a_trailing_slash_is_not_guarded(
    blocked_client: TestClient, path: str, status: int
) -> None:
    response = blocked_client.get(path)

    assert response.status_code == status
    if status == 503:
        assert response.json()["error"]["code"] == PRECONDITIONS_FAILED


def test_every_route_shares_one_report_within_the_ttl() -> None:
    gate, clock = Gate(INFERENCE_DOWN, GREEN), Clock(100.0)
    with TestClient(create_app(gate, clock=clock)) as client:
        assert client.get("/").status_code == 503
        assert client.get("/api/health").status_code == 503
        assert client.get("/api/gate").json()["data"]["green"] is False
        assert client.get("/api/applications").status_code == 503
        assert gate.calls == 1
        clock.now += GATE_TTL_SECONDS
        assert client.get("/").status_code == 200

    assert gate.calls == 2
    assert GATE_TTL_SECONDS == 2.0


def test_simultaneous_requests_run_the_gate_once() -> None:
    started, release = threading.Event(), threading.Event()
    calls: list[int] = []

    def slow_gate() -> GateReport:
        calls.append(1)
        started.set()
        release.wait(5)
        return GREEN

    cached = CachedGate(slow_gate, ttl=GATE_TTL_SECONDS, clock=Clock(100.0))
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(cached.report) for _ in range(8)]
        assert started.wait(5)
        release.set()
        reports = [future.result(timeout=5) for future in futures]

    assert calls == [1]
    assert all(report is GREEN for report in reports)


def test_the_page_asks_for_a_restart_when_the_keychain_failed() -> None:
    page = render_gate_page(_report(FAIL, PASS, PASS))

    assert "restart ProPulse with `uv run python -m companion start`" in page
    assert RESTART_NOTE.split(":")[0] in page
    assert RELOAD_NOTE not in page
    assert RELOAD_NOTE in render_gate_page(INFERENCE_DOWN)


def test_the_unavailable_message_names_the_app_url() -> None:
    assert f"http://127.0.0.1:{PORT}" == APP_URL


def test_creating_the_app_runs_no_check() -> None:
    gate = Gate(GREEN)

    create_app(gate)

    assert gate.calls == 0


def test_no_interactive_docs_are_served(green_client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert green_client.get(path).status_code == 404


def test_the_gate_page_forbids_scripts_framing_and_sniffing(blocked_client: TestClient) -> None:
    headers = blocked_client.get("/").headers

    assert headers["content-security-policy"] == GATE_PAGE_CONTENT_SECURITY_POLICY
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


def test_in_normal_mode_only_the_model_routes_read_the_gate() -> None:
    gate = Gate(INFERENCE_DOWN)
    with TestClient(create_app(gate, mode=ServeMode.NORMAL, ttl=0)) as client:
        assert client.get("/api/applications").status_code == 404
        assert client.get("/api/offers/abc").status_code == 404
        assert gate.calls == 0
        response = client.post("/api/offers/abc/adapt")
        assert gate.calls == 1

    assert response.status_code == 503
    assert response.json()["error"]["code"] == PRECONDITIONS_FAILED


def test_a_changed_gate_is_reported_once_per_change() -> None:
    changes: list[GateReport] = []
    gate = Gate(GREEN, GREEN, INFERENCE_DOWN, INFERENCE_DOWN, GREEN)
    cached = CachedGate(gate, ttl=0, clock=Clock(100.0), on_change=changes.append)

    for _ in range(5):
        cached.report()

    assert changes == [INFERENCE_DOWN, GREEN]
