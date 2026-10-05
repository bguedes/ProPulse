"""A foreign ``Host`` is refused before anything runs, and every state-changing route refuses a
cross-site request (epic-2 retro action A1: DNS rebinding, and one client guard)."""

from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from propulse.api import app as app_module
from propulse.api.app import create_app
from propulse.api.criteria import CRITERIA_PATH, build_criteria_router
from propulse.api.cv import build_cv_router
from propulse.api.offers import OFFERS_PATH, build_offers_router
from propulse.api.package import build_package_router
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition

CLI = {"X-ProPulse-Client": "cli"}
FINGERPRINT = "0123456789abcdef"
CLI_MESSAGE = "this route requires the header X-ProPulse-Client: cli"

type Build = Callable[[Mock], APIRouter]

# The five routes that used the bare header check before A1, each with a body that passes
# FastAPI's own validation, so the answer is the guard's.
ROUTES: list[tuple[str, Build, str, str, object]] = [
    ("offer-add", lambda s: build_offers_router(s), "POST", OFFERS_PATH, {}),
    ("offer-score", lambda s: build_offers_router(Mock(), s), "POST", "/api/offers/41/score", {}),
    ("criteria-write", lambda s: build_criteria_router(s), "PUT", CRITERIA_PATH, {}),
    ("package-adapt", lambda s: build_package_router(s), "POST", "/api/offers/41/adapt", {}),
    (
        "cv-required-flag",
        lambda s: build_cv_router(s),
        "PUT",
        f"/api/cv/claims/{FINGERPRINT}/required",
        {"required": True},
    ),
]
ROUTE_IDS = [route[0] for route in ROUTES]
ROUTE_ARGS = [route[1:] for route in ROUTES]
# Story 9.1: the score route takes the app's header too (the Brief's "Noter maintenant").
CLI_ONLY = [route for route in ROUTES if route[0] != "offer-score"]
CLI_ONLY_IDS = [route[0] for route in CLI_ONLY]
CLI_ONLY_ARGS = [route[1:] for route in CLI_ONLY]
APP_OR_CLI_MESSAGE = "this route requires the header X-ProPulse-Client: app or cli"


def _green() -> GateReport:
    return GateReport(
        results=tuple(
            CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
            for item in Precondition
        )
    )


@pytest.fixture
def shipped_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop the tests' ``testserver``: only the shipped allow-list applies."""
    monkeypatch.setattr(app_module, "TEST_HOSTS", ())


def test_the_shipped_allow_list_is_the_loopback_names_only() -> None:
    assert app_module.ALLOWED_HOSTS == ("127.0.0.1", "localhost")


@pytest.fixture
def frontend(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>ProPulse</title>", encoding="utf-8")
    (dist / "assets" / "x.js").write_text("export {};", encoding="utf-8")
    return dist


@pytest.mark.usefixtures("shipped_hosts")
@pytest.mark.parametrize(
    "path", ["/", "/api/gate", "/api/health", "/assets/x.js", "/api/cv/claims", OFFERS_PATH]
)
def test_a_rebound_host_is_refused_before_anything_runs(path: str, frontend: Path) -> None:
    gate = Mock(side_effect=_green)
    cv, offers = Mock(), Mock()
    app = create_app(gate, cv=cv, offers=offers, frontend=frontend, ttl=0)
    client = TestClient(app, base_url="http://evil.example:8000")

    response = client.get(path)

    assert response.status_code == 400
    assert response.text == "Invalid host header"
    gate.assert_not_called()
    assert cv.mock_calls == []
    assert offers.mock_calls == []


@pytest.mark.usefixtures("shipped_hosts")
@pytest.mark.parametrize("base", ["http://127.0.0.1:8000", "http://localhost:8000"])
def test_the_loopback_names_are_served(base: str) -> None:
    client = TestClient(create_app(_green, ttl=0), base_url=base)

    assert client.get("/api/health").status_code == 200
    assert client.get("/api/gate").status_code == 200


def _client(router: APIRouter) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(("build", "method", "path", "body"), ROUTE_ARGS, ids=ROUTE_IDS)
@pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
def test_a_cross_site_cli_request_is_refused(
    build: Build, method: str, path: str, body: object, site: str
) -> None:
    service = Mock()
    client = _client(build(service))

    response = client.request(method, path, headers={**CLI, "Sec-Fetch-Site": site}, json=body)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert service.mock_calls == []


@pytest.mark.parametrize(("build", "method", "path", "body"), ROUTE_ARGS, ids=ROUTE_IDS)
@pytest.mark.parametrize(
    "headers", [CLI, {**CLI, "Sec-Fetch-Site": "same-origin"}], ids=["no-fetch-site", "same-origin"]
)
def test_the_cli_itself_passes_the_guard(
    build: Build, method: str, path: str, body: object, headers: dict[str, str]
) -> None:
    client = _client(build(Mock()))

    response = client.request(method, path, headers=headers, json=body)

    assert response.status_code != 403
    if response.headers.get("content-type", "").startswith("application/json"):
        assert (response.json().get("error") or {}).get("code") != "forbidden"


@pytest.mark.parametrize(("build", "method", "path", "body"), CLI_ONLY_ARGS, ids=CLI_ONLY_IDS)
@pytest.mark.parametrize(
    "headers", [{}, {"X-ProPulse-Client": "app"}], ids=["no-header", "app-header"]
)
def test_a_request_without_the_cli_header_is_refused_with_its_message(
    build: Build, method: str, path: str, body: object, headers: dict[str, str]
) -> None:
    service = Mock()
    client = _client(build(service))

    response = client.request(method, path, headers=headers, json=body)

    assert response.status_code == 403
    assert response.json()["error"]["message"] == CLI_MESSAGE
    assert service.mock_calls == []


def test_the_score_route_takes_the_app_from_the_same_origin_only() -> None:
    scoring = Mock()
    client = _client(build_offers_router(Mock(), scoring))
    app = {"X-ProPulse-Client": "app"}

    bare = client.post("/api/offers/41/score")
    cross = client.post("/api/offers/41/score", headers={**app, "Sec-Fetch-Site": "cross-site"})
    same = client.post("/api/offers/41/score", headers={**app, "Sec-Fetch-Site": "same-origin"})

    assert bare.status_code == 403
    assert bare.json()["error"]["message"] == APP_OR_CLI_MESSAGE
    assert cross.status_code == 403
    assert same.status_code != 403
