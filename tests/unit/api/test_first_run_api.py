"""First run in the app's own voice (story 2.8): the serving modes, the typed gate report,
and the CV import routes the first-run panel calls with the app's header."""

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Final
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from propulse import observability
from propulse.api.app import create_app, model_route
from propulse.api.gate import FirstRunSource, ServeMode
from propulse.domain.claims import ClaimStatus
from propulse.domain.cv import CvSummary, ExperienceLine
from propulse.domain.inputs import ConfirmResult, DraftStarted
from propulse.domain.llm import HostedRoute, LlmRole, Provider
from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    evaluate,
)
from propulse.ports.errors import StoreUnavailable
from scripts.export_openapi import build_schema
from tests.fixtures.cv.fakes import RecordingSink

INDEX = '<!DOCTYPE html><html><body><div id="root"></div></body></html>'
SCRIPT = "console.log('shell');"
DRAFT_ID = UUID("0190a0cf-41d9-7c3e-b854-acebc96fc3d0")
APP = {"X-ProPulse-Client": "app"}
CLI = {"X-ProPulse-Client": "cli"}
ROUTE = HostedRoute(
    role=LlmRole.SCORER,
    provider=Provider.OPENAI_COMPATIBLE,
    endpoint="openrouter",
    model="openai/gpt-oss-120b",
    data_policy="an aggregator sees each request",
)


def _report(*outcomes: CheckOutcome, hosted: tuple[HostedRoute, ...] = ()) -> GateReport:
    checks = {
        item: (
            lambda item=item, outcome=outcome: CheckResult(
                precondition=item,
                outcome=outcome,
                resolved=f"{item.value}:value",
                remedy=None if outcome is CheckOutcome.PASS else f"fix {item.value}",
            )
        )
        for item, outcome in zip(ORDER, outcomes, strict=True)
    }
    return evaluate(checks, hosted)


PASS, FAIL = CheckOutcome.PASS, CheckOutcome.FAIL
GREEN = _report(PASS, PASS, PASS)
MODEL_DOWN = _report(PASS, FAIL, PASS)
NO_CV = _report(PASS, PASS, FAIL)


class Settings:
    """An in-memory settings repository holding ``documents``; ``fail`` makes reads raise."""

    def __init__(self, documents: dict[str, JsonValue] | None = None) -> None:
        self.documents: dict[str, JsonValue] = documents or {}
        self.fail = False

    def read(self, key: str) -> JsonValue | None:
        if self.fail:
            raise StoreUnavailable("secret detail")
        return self.documents.get(key)

    def write(self, key: str, value: JsonValue) -> None:
        self.documents[key] = value

    def update(
        self, key: str, patch: Mapping[str, JsonValue]
    ) -> tuple[JsonValue | None, dict[str, JsonValue]]:
        previous = self.read(key)
        merged: dict[str, JsonValue] = {**(previous if isinstance(previous, dict) else {}), **patch}
        self.write(key, merged)
        return previous, merged


SUMMARY = CvSummary(
    summary_sentences=2,
    experience=(ExperienceLine(employer="Example Corp", role="Architect", period_text="2021"),),
    education=1,
    certifications=0,
    languages=2,
    voice_samples=0,
    claim_count=8,
    source_coverage_percent=97,
)


class Cv:
    """A CV service that records its calls."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def start_import(self) -> DraftStarted:
        self.calls.append("import")
        return DraftStarted(draft_id=DRAFT_ID, summary=SUMMARY)

    def confirm(self, draft_id: UUID) -> ConfirmResult:
        self.calls.append("confirm")
        return ConfirmResult(status="created", version=1, claim_count=8, source_deleted=True)

    def discard_draft(self, draft_id: UUID) -> None:
        self.calls.append("discard")

    def claims(self) -> list[ClaimStatus]:
        self.calls.append("claims")
        return []

    def set_required(self, fingerprint: str, required: bool) -> ClaimStatus:
        raise AssertionError("not used")


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    built = tmp_path / "dist"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text(INDEX, encoding="utf-8")
    (built / "assets" / "index-abc.js").write_text(SCRIPT, encoding="utf-8")
    return built


def _app(
    report: GateReport,
    mode: ServeMode,
    *,
    frontend: Path | None = None,
    cv: Cv | None = None,
    version: int | None = None,
    settings: Settings | None = None,
) -> TestClient:
    store = Settings() if settings is None else settings
    source = FirstRunSource(lambda: version, store)
    app = create_app(
        lambda: report,
        cv=cv,
        settings=store,
        first_run=source,
        mode=mode,
        frontend=frontend,
        ttl=0,
    )
    return TestClient(app)


# --------------------------------------------------------------------------- serving


def test_normal_mode_serves_the_shell_and_its_bundles_while_red(dist: Path) -> None:
    client = _app(NO_CV, ServeMode.NORMAL, frontend=dist)

    page = client.get("/")
    bundle = client.get("/assets/index-abc.js")

    assert (page.status_code, page.text) == (200, INDEX)
    assert "content-security-policy" in page.headers
    assert (bundle.status_code, bundle.text) == (200, SCRIPT)
    assert bundle.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_normal_mode_lets_every_route_but_the_model_ones_through_while_red(dist: Path) -> None:
    client = _app(MODEL_DOWN, ServeMode.NORMAL, frontend=dist, cv=Cv())

    # 404: no router is mounted for the path here, so the guard let it reach routing.
    for method, path, status in (
        ("GET", "/api/cv/claims", 200),
        ("PUT", "/api/settings/ui/welcomed", 200),
        ("GET", "/api/cv/importer", 404),
        ("GET", "/api/offers", 404),
        ("GET", "/api/offers/abc/score", 404),
        ("POST", "/api/offers/abc/score/extra", 404),
        ("POST", "/api/offers/abc/hydrate", 404),
        ("GET", "/offers/abc/package", 404),
    ):
        response = client.request(method, path, headers=APP)
        assert response.status_code == status, (method, path)
    assert client.get("/api/health").status_code == 503


@pytest.mark.parametrize(
    "path",
    [
        "/api/offers/abc/score",
        "/api/offers/abc/adapt",
        "/api/offers/abc/adapt/",
        "/api/offers/abc/generate",
    ],
)
def test_normal_mode_refuses_the_model_routes_while_red(path: str) -> None:
    client = _app(MODEL_DOWN, ServeMode.NORMAL)

    response = client.post(path, headers=APP)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "preconditions_failed"


MODEL_ROUTES: Final = frozenset(
    {
        ("POST", "/api/offers/{ref}/score"),
        ("POST", "/api/offers/{ref}/adapt"),
        ("POST", "/api/offers/{ref}/generate"),  # starts a job whose worker calls the models
        ("POST", "/api/offers/{ref}/ensemble"),  # runs the three adapters and the Judge
    }
)
"""The routes that call a model, refused in normal mode while the gate is red."""
OPEN_MODEL_ROUTES: Final = frozenset({("POST", "/api/cv/import")})
"""A route that calls a model and stays open while red: the first-run panel needs it."""
NO_MODEL_ROUTES: Final = frozenset(
    {
        ("GET", "/api/employers/proposals"),
        ("POST", "/api/employers/proposals/{proposal_id}/accept"),
        ("POST", "/api/employers/proposals/{proposal_id}/reject"),
        ("POST", "/api/employers/proposals/{proposal_id}/reject-match"),
        ("POST", "/api/employers/proposals/{proposal_id}/exclude"),
        ("POST", "/api/employers/entries/{entry_id}/revoke"),
        ("POST", "/api/employers/url-proposal/preview"),
        ("POST", "/api/employers/url-proposal/accept"),
        ("GET", "/"),
        ("GET", "/api/gate"),
        ("GET", "/api/health"),
        ("POST", "/api/cv/import/{draft_id}/confirm"),
        ("DELETE", "/api/cv/import/{draft_id}"),
        ("GET", "/api/cv/claims"),
        ("PUT", "/api/cv/claims/{fingerprint}/required"),
        ("POST", "/api/offers"),  # stores the Offer; scoring is queued behind the worker's gate
        ("GET", "/api/offers"),
        ("GET", "/api/offers/{ref}"),
        ("GET", "/api/offers/{ref}/brief"),  # reads the stored Brief; no model is called
        ("GET", "/api/offers/{ref}/ensemble/latest"),  # reads the stored run (story 4.4)
        ("GET", "/api/offers/{ref}/ensemble/estimate"),  # projects a run's cost; no model (4.6)
        ("POST", "/api/offers/{ref}/ensemble/override"),  # records a choice; no model (4.5)
        ("PUT", "/api/offers/{ref}/dream"),
        ("POST", "/api/offers/{ref}/unhide"),
        ("POST", "/api/offers/{ref}/form/read"),  # a visible browser reads the form; no model
        ("POST", "/api/offers/{ref}/form/prefill"),  # freezes; a visible browser fills; no model
        ("POST", "/api/offers/{ref}/form/prefill/acknowledge"),  # a marker row; no model
        ("GET", "/api/offers/{ref}/form/prefill/sent"),  # the question re-read (9.6); no model
        ("POST", "/api/offers/{ref}/form/prefill/sent"),  # a question record; no model
        ("POST", "/api/offers/{ref}/hydrate"),  # stores pasted text; scoring is queued
        ("POST", "/api/offers/{ref}/posting-match/confirm"),  # stores the read; scoring queued
        ("POST", "/api/offers/{ref}/posting-match/reject"),  # reads a posting; no model
        ("PUT", "/api/offers/{ref}/answers/{field}"),  # stores the user's edit of an answer
        ("DELETE", "/api/offers/{ref}/answers/{field}"),  # clears it
        ("GET", "/api/criteria"),
        ("PUT", "/api/criteria"),
        ("POST", "/api/offers/{ref}/package"),  # exports the stored adaptation
        ("POST", "/api/offers/{ref}/application/mark-submitted"),  # records the user's action
        ("GET", "/api/jobs/{job_id}"),  # reads a stored job
        ("GET", "/api/jobs/{job_id}/events"),  # streams its stored events
        ("GET", "/offers/{ref}/package"),
        ("POST", "/api/watcher/run"),
        ("GET", "/api/watcher"),
        ("GET", "/api/settings/ui"),
        ("PUT", "/api/settings/ui"),
        ("PUT", "/api/settings/ui/welcomed"),
        ("GET", "/api/cost"),
    }
)
"""The routes that call no model, let through in normal mode while the gate is red."""


def test_every_route_is_classified_as_calling_a_model_or_not() -> None:
    # A new route fails here until it is placed: refused while red, or calling no model.
    routes = {
        (method.upper(), path)
        for path, operations in build_schema()["paths"].items()
        for method in operations
    }

    assert routes == MODEL_ROUTES | OPEN_MODEL_ROUTES | NO_MODEL_ROUTES
    for method, template in routes:
        path = re.sub(r"\{[^}]+\}", "abc", template)
        assert model_route(method, path) is ((method, template) in MODEL_ROUTES), template


def test_normal_mode_lets_the_model_routes_through_once_green() -> None:
    response = _app(GREEN, ServeMode.NORMAL).post("/api/offers/abc/score", headers=APP)

    assert response.status_code == 404  # no Offer router here: reached routing, not the guard


def test_normal_mode_answers_the_stored_colour_mode_while_red() -> None:
    settings = Settings({"ui": {"theme": "lamplight"}})
    client = _app(MODEL_DOWN, ServeMode.NORMAL, settings=settings)

    response = client.get("/api/settings/ui")

    assert response.status_code == 200
    assert response.json()["data"] == {"theme": "lamplight"}


def test_normal_mode_without_a_build_keeps_the_gate_page() -> None:
    response = _app(NO_CV, ServeMode.NORMAL).get("/")

    assert response.status_code == 503
    assert "ProPulse cannot start yet" in response.text


@pytest.mark.parametrize("path", ["/", "/assets/index-abc.js"])
def test_error_mode_keeps_the_gate_page_even_with_a_build(dist: Path, path: str) -> None:
    response = _app(MODEL_DOWN, ServeMode.ERROR, frontend=dist).get(path)

    assert response.status_code == 503
    assert "ProPulse cannot start yet" in response.text
    assert INDEX not in response.text


def test_error_mode_lets_no_import_route_through_while_red() -> None:
    cv = Cv()
    client = _app(NO_CV, ServeMode.ERROR, cv=cv)

    response = client.post("/api/cv/import", headers=CLI)

    assert response.json()["error"]["code"] == "preconditions_failed"
    assert cv.calls == []


def test_the_default_mode_is_error(dist: Path) -> None:
    client = TestClient(create_app(lambda: NO_CV, frontend=dist, ttl=0))

    assert client.get("/").status_code == 503
    assert client.get("/api/gate").json()["data"]["first_run"] is None


def test_green_serves_the_shell_in_both_modes(dist: Path) -> None:
    for mode in ServeMode:
        assert _app(GREEN, mode, frontend=dist).get("/").text == INDEX


# --------------------------------------------------------------------------- the gate report


def test_the_gate_report_carries_the_first_run_in_normal_mode() -> None:
    settings = Settings({"ui": {"theme": "daylight", "welcomed": True}})
    client = _app(NO_CV, ServeMode.NORMAL, version=3, settings=settings)

    data = client.get("/api/gate").json()["data"]

    assert data["green"] is False
    assert [check["precondition"] for check in data["checks"]] == [
        "keychain",
        "local_inference",
        "cv_location",
    ]
    assert data["checks"][2]["remedy"] == "fix cv_location"
    assert data["first_run"] == {"cv_version": 3, "welcomed": True}


def test_a_fresh_store_reads_no_version_and_not_welcomed() -> None:
    data = _app(GREEN, ServeMode.NORMAL).get("/api/gate").json()["data"]

    assert data["first_run"] == {"cv_version": None, "welcomed": False}


def test_error_mode_serves_no_first_run() -> None:
    data = _app(NO_CV, ServeMode.ERROR, version=3).get("/api/gate").json()["data"]

    assert data["first_run"] is None


def test_an_unreadable_first_run_is_null_and_recorded(sink: RecordingSink) -> None:
    settings = Settings()
    settings.fail = True

    response = _app(NO_CV, ServeMode.NORMAL, settings=settings).get("/api/gate")

    assert response.status_code == 200
    assert response.json()["data"]["first_run"] is None
    assert "secret detail" not in response.text
    [entry] = sink.by_event("api.request_failed")
    assert entry.status == "first_run_unreadable"


def test_a_hosted_route_is_served_with_its_label() -> None:
    report = _report(PASS, PASS, PASS, hosted=(ROUTE,))

    [line] = _app(report, ServeMode.NORMAL).get("/api/gate").json()["data"]["hosted"]

    assert line == {
        "role": "SCORER",
        "provider": "openai_compatible",
        "endpoint": "openrouter",
        "model": "openai/gpt-oss-120b",
        "data_policy": "an aggregator sees each request",
        "fallback": False,
        "provider_label": "openrouter",
    }


def test_the_schema_types_the_gate_report() -> None:
    schema = create_app(lambda: GREEN).openapi()
    route = schema["paths"]["/api/gate"]["get"]
    schemas = schema["components"]["schemas"]

    assert route["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/GateEnvelope"
    }
    assert set(schemas["GateData"]["properties"]) == {"green", "checks", "hosted", "first_run"}
    assert "provider_label" in schemas["HostedLine"]["required"]
    assert set(schemas["FirstRun"]["properties"]) == {"cv_version", "welcomed"}


# --------------------------------------------------------------------------- the CV import


def test_the_panel_imports_confirms_and_discards_while_red(dist: Path) -> None:
    cv = Cv()
    client = _app(NO_CV, ServeMode.NORMAL, frontend=dist, cv=cv)
    same_origin = {**APP, "Sec-Fetch-Site": "same-origin"}

    started = client.post("/api/cv/import", headers=same_origin)
    confirmed = client.post(f"/api/cv/import/{DRAFT_ID}/confirm", headers=same_origin)
    discarded = client.delete(f"/api/cv/import/{DRAFT_ID}", headers=same_origin)

    assert started.status_code == 200
    summary = started.json()["data"]["summary"]
    assert (summary["claim_count"], summary["source_coverage_percent"]) == (8, 97)
    assert confirmed.json()["data"]["version"] == 1
    assert discarded.json() == {"ok": True, "data": None, "error": None, "meta": {}}
    assert cv.calls == ["import", "confirm", "discard"]


@pytest.mark.parametrize("headers", [APP, CLI])
def test_the_import_routes_accept_the_app_and_the_cli(headers: dict[str, str]) -> None:
    cv = Cv()
    client = _app(GREEN, ServeMode.NORMAL, cv=cv)

    assert client.post("/api/cv/import", headers=headers).status_code == 200
    assert cv.calls == ["import"]


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/cv/import"),
        ("POST", f"/api/cv/import/{DRAFT_ID}/confirm"),
        ("DELETE", f"/api/cv/import/{DRAFT_ID}"),
    ],
)
def test_a_cross_origin_import_request_is_refused(method: str, path: str, site: str) -> None:
    cv = Cv()
    client = _app(NO_CV, ServeMode.NORMAL, cv=cv)

    response = client.request(method, path, headers={**APP, "Sec-Fetch-Site": site})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert cv.calls == []


@pytest.mark.parametrize("headers", [{}, {"X-ProPulse-Client": "page"}])
def test_an_import_without_a_known_client_is_refused(headers: dict[str, str]) -> None:
    cv = Cv()

    response = _app(GREEN, ServeMode.NORMAL, cv=cv).post("/api/cv/import", headers=headers)

    assert response.status_code == 403
    assert "X-ProPulse-Client: app or cli" in response.json()["error"]["message"]
    assert cv.calls == []


def test_the_claims_flag_still_accepts_the_cli_only() -> None:
    client = _app(GREEN, ServeMode.NORMAL, cv=Cv())

    response = client.put(
        "/api/cv/claims/0123456789abcdef/required", json={"required": True}, headers=APP
    )

    assert response.status_code == 403


def test_the_schema_types_the_import_routes() -> None:
    schema = create_app(lambda: GREEN, cv=Cv()).openapi()
    ok = "#/components/schemas/"

    def body(path: str, method: str) -> object:
        response = schema["paths"][path][method]["responses"]["200"]
        return response["content"]["application/json"]["schema"]

    assert body("/api/cv/import", "post") == {"$ref": f"{ok}DraftStartedEnvelope"}
    assert body("/api/cv/import/{draft_id}/confirm", "post") == {
        "$ref": f"{ok}ConfirmResultEnvelope"
    }
    assert body("/api/cv/import/{draft_id}", "delete") == {"$ref": f"{ok}DiscardEnvelope"}
