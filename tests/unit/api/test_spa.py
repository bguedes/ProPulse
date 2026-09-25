"""The built frontend at ``/`` once the gate is green, the gate page otherwise (story 2.5)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import FRONTEND_DIST, SPA_CONTENT_SECURITY_POLICY, create_app
from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    evaluate,
)

INDEX = (
    '<!DOCTYPE html><html><body><div id="root"></div>'
    '<script type="module" src="/assets/index-abc.js"></script></body></html>'
)
SCRIPT = "console.log('shell');"
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def _report(outcome: CheckOutcome) -> GateReport:
    checks = {
        item: (
            lambda item=item: CheckResult(
                precondition=item,
                outcome=outcome,
                resolved="value",
                remedy=None if outcome is CheckOutcome.PASS else "fix it",
            )
        )
        for item in ORDER
    }
    return evaluate(checks)


GREEN = _report(CheckOutcome.PASS)
RED = _report(CheckOutcome.FAIL)


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    built = tmp_path / "dist"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text(INDEX, encoding="utf-8")
    (built / "assets" / "index-abc.js").write_text(SCRIPT, encoding="utf-8")
    return built


class Switch:
    """A gate whose report the test flips."""

    def __init__(self, report: GateReport) -> None:
        self.report = report

    def __call__(self) -> GateReport:
        return self.report


def test_the_policy_is_the_specified_one() -> None:
    assert SPA_CONTENT_SECURITY_POLICY == CSP


def test_a_green_gate_serves_the_built_shell_with_its_headers(dist: Path) -> None:
    with TestClient(create_app(lambda: GREEN, frontend=dist, ttl=0)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert response.text == INDEX
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in response.headers


def test_a_red_gate_serves_the_gate_page_even_with_a_build(dist: Path) -> None:
    with TestClient(create_app(lambda: RED, frontend=dist, ttl=0)) as client:
        response = client.get("/")

    assert response.status_code == 503
    assert "fix it" in response.text
    assert INDEX not in response.text


def test_the_page_follows_the_gate(dist: Path) -> None:
    gate = Switch(RED)
    with TestClient(create_app(gate, frontend=dist, ttl=0)) as client:
        assert client.get("/").status_code == 503
        gate.report = GREEN
        assert client.get("/").text == INDEX
        gate.report = RED
        assert client.get("/").status_code == 503


def test_the_bundles_are_served_under_assets_once_green(dist: Path) -> None:
    with TestClient(create_app(lambda: GREEN, frontend=dist, ttl=0)) as client:
        response = client.get("/assets/index-abc.js")
        missing = client.get("/assets/nope.js")

    assert response.status_code == 200
    assert response.text == SCRIPT
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert missing.status_code == 404
    assert "immutable" not in missing.headers.get("cache-control", "")


def test_the_bundles_are_gated(dist: Path) -> None:
    with TestClient(create_app(lambda: RED, frontend=dist, ttl=0)) as client:
        response = client.get("/assets/index-abc.js")

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("text/html")


def test_no_path_escapes_the_assets_directory(dist: Path) -> None:
    (dist.parent / "secret.txt").write_text("secret", encoding="utf-8")
    with TestClient(create_app(lambda: GREEN, frontend=dist, ttl=0)) as client:
        for path in ("/assets/../index.html", "/assets/%2e%2e/%2e%2e/secret.txt"):
            assert "secret" not in client.get(path).text


@pytest.mark.parametrize("frontend", [None, "missing"])
def test_without_a_build_a_green_gate_serves_the_ready_page(
    tmp_path: Path, frontend: str | None
) -> None:
    directory = None if frontend is None else tmp_path / frontend
    with TestClient(create_app(lambda: GREEN, frontend=directory, ttl=0)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "ProPulse is ready" in response.text
    assert "content-security-policy" not in response.headers


def test_the_build_is_looked_for_beside_the_package() -> None:
    assert FRONTEND_DIST.parts[-2:] == ("frontend", "dist")
    assert (FRONTEND_DIST.parent / "package.json").is_file()


def test_an_index_without_assets_is_no_build(dist: Path) -> None:
    for asset in (dist / "assets").iterdir():
        asset.unlink()
    (dist / "assets").rmdir()
    with TestClient(create_app(lambda: GREEN, frontend=dist, ttl=0)) as client:
        response = client.get("/")

    assert "ProPulse is ready" in response.text
    assert INDEX not in response.text


@pytest.mark.parametrize("broken", ["undecodable", "directory"])
def test_an_unreadable_index_is_no_build(dist: Path, broken: str) -> None:
    index = dist / "index.html"
    index.unlink()
    if broken == "undecodable":
        index.write_bytes(bytes([0xFF, 0xFE, 0xFA]) + b" not utf-8")
    else:
        index.mkdir()

    with TestClient(create_app(lambda: GREEN, frontend=dist, ttl=0)) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "ProPulse is ready" in response.text


def test_the_build_is_read_once_so_a_rebuild_needs_a_restart(dist: Path) -> None:
    app = create_app(lambda: GREEN, frontend=dist, ttl=0)
    (dist / "index.html").write_text("rebuilt", encoding="utf-8")

    with TestClient(app) as client:
        assert client.get("/").text == INDEX
    with TestClient(create_app(lambda: GREEN, frontend=dist, ttl=0)) as client:
        assert client.get("/").text == "rebuilt"
