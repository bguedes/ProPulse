"""The adaptation surfaces (stories 3.1, 3.4, 3.5): adapt and package routes, the page, the CLI."""

import argparse
import base64
import hashlib
import re
from collections.abc import Iterator
from html import escape
from typing import Any, ClassVar
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.offer_cli import adapt_timeout, add_offer_parser, run_offer
from propulse.api.offer_client import (
    ADAPT_ATTEMPTS,
    OfferApiError,
    OfferClient,
    adapt_read_timeout,
)
from propulse.api.package import ADAPT_DEGRADED_MESSAGE, ADAPT_FAILED_MESSAGE
from propulse.api.package_page import (
    AGAIN_NOTE_PREFIX,
    COMMAND_SCRIPT,
    CONTENT_SECURITY_POLICY,
    FROZEN_NOTE_PREFIX,
    MARKER_NOTE,
    PASSED_NOTE,
    SCRIPT,
    STYLE,
    TONE_HEADING,
    TONE_LABELS,
    TONE_NOTE,
    VERSION_PREFIX,
    VERSION_SUFFIX,
    render_package_page,
)
from propulse.config.models import ImportBudgetError, call_budget, load_model_config
from propulse.domain.adaptation import Adaptation
from propulse.domain.answers import DraftedAnswer, NewAnswerDraft
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.cv import CvDocument
from propulse.domain.jobs import JobStatus
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.domain.tone import MAX_MEAN_WORDS, ToneRule, ToneViolation
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_package import Package
from propulse.pipeline.results import StageResult, StageStatus
from propulse.pipeline.stages.adapt import MAX_ATTEMPTS
from propulse.ports.errors import (
    AnswersStale,
    CostCapExceeded,
    GenerationRunning,
    LlmUnavailable,
)
from tests.fixtures.adaptation import (
    ADAPTED_MARKER,
    HOST_PATH,
    adapted_document,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.package_rig import CLI, GREEN, PAGE_URL, RED, Rig
from tests.fixtures.scoring import cv_version, offer

EXTERNAL = re.compile(r"""(?:(?<![-\w])(?:src|href)=|@import|url\(|//[a-z])""", re.IGNORECASE)
"""An attribute loading a resource, a CSS import or URL, or a protocol-relative/absolute URL."""


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _error(response: Any) -> tuple[int, str, str]:  # noqa: ANN401 - an httpx response
    body = response.json()
    assert body["ok"] is False and body["data"] is None
    return response.status_code, body["error"]["code"], body["error"]["message"]


def test_adapt_answers_the_run_and_the_page_url(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document(), adapted_document())

    first = rig.client.post("/api/offers/1/adapt")
    again = rig.client.post("/api/offers/1/adapt")
    forced = rig.client.post("/api/offers/1/adapt?force=true")

    data = first.json()["data"]
    assert first.status_code == 200
    assert (data["status"], data["cache_hit"], data["display_no"]) == ("ok", False, 1)
    assert data["url"] == PAGE_URL
    assert re.fullmatch(r"[0-9a-f]{16}", data["run_key"])
    assert again.json()["data"]["cache_hit"] is True
    assert forced.json()["data"]["run_key"] != data["run_key"]
    assert rig.gateway.roles().count(LlmRole.CV_ADAPTER) == 2
    assert rig.adaptations.rows[0].target_language == "fr"
    assert ADAPTED_MARKER not in first.text


def test_adapt_needs_the_cli_header(rig: Rig) -> None:
    rig.add()

    response = TestClient(rig.client.app).post("/api/offers/1/adapt")

    assert _error(response)[:2] == (403, "forbidden")


@pytest.mark.parametrize(
    ("path", "field"),
    [("/api/offers/abc/adapt", "ref"), ("/api/offers/1/adapt?force=maybe", "force")],
)
def test_adapt_refuses_a_malformed_request(rig: Rig, path: str, field: str) -> None:
    status, code, message = _error(rig.client.post(path))

    assert (status, code) == (422, "invalid_input")
    assert message.startswith(field)


def test_adapt_an_unknown_offer_is_not_found(rig: Rig) -> None:
    assert _error(rig.client.post("/api/offers/7/adapt"))[:2] == (404, "offer_not_found")


@pytest.mark.parametrize(
    ("setup", "code", "remedy"),
    [
        (
            lambda rig: rig.add(hydration="snippet_only"),
            "offer_not_hydrated",
            "companion offer hydrate 1",
        ),
        (lambda rig: rig.add(scored=False), "offer_not_scored", "offer score 1"),
        (
            lambda rig: (rig.add(), setattr(rig.inputs, "versions", [])),
            "no_cv_imported",
            "cv import",
        ),
    ],
)
def test_a_missing_precondition_is_a_conflict_naming_its_remedy(
    rig: Rig,
    setup: Any,  # noqa: ANN401 - a setup callable
    code: str,
    remedy: str,
) -> None:
    setup(rig)

    status, got, message = _error(rig.client.post("/api/offers/1/adapt"))

    assert (status, got) == (409, code)
    assert remedy in message
    assert rig.gateway.calls == []


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (LlmUnavailable("no server answered for CV_ADAPTER"), "adapt_failed"),
        (CostCapExceeded(month_to_date=1, projection=2, cap=2), "cost_cap_exceeded"),
    ],
)
def test_a_failed_or_held_back_run_is_unavailable(rig: Rig, failure: Exception, code: str) -> None:
    rig.add()
    rig.gateway.script(failure)

    status, got, _ = _error(rig.client.post("/api/offers/1/adapt"))

    assert (status, got) == (503, code)
    assert rig.exporter.exported == []


class Unexplained:
    """A package service whose adapt answers ``status`` without a reason."""

    def __init__(self, status: StageStatus) -> None:
        self.status: StageStatus = status

    def adapt(
        self, ref: UUID | int, *, force: bool = False
    ) -> tuple[Offer, StageResult[Adaptation]]:
        return offer(), StageResult(status=self.status, run_key="a" * 16)

    def package(self, ref: UUID | int) -> Package:
        raise NotImplementedError

    def preview(self, ref: UUID | int) -> Package:
        raise NotImplementedError


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        ("failed", "adapt_failed", ADAPT_FAILED_MESSAGE),
        ("degraded", "cost_cap_exceeded", ADAPT_DEGRADED_MESSAGE),
    ],
)
def test_a_run_without_a_reason_answers_a_message_naming_a_remedy(
    status: StageStatus, code: str, message: str
) -> None:
    offers = ManualOfferService(MemoryOffers())
    app = create_app(lambda: GREEN, offers=offers, package=Unexplained(status), ttl=0)

    response = TestClient(app, headers=CLI).post("/api/offers/1/adapt")

    assert _error(response) == (503, code, message)
    assert "run offer adapt again" in message


PAGE = {"X-ProPulse-Client": "page"}


def _adapted(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")


def _post_package(rig: Rig, headers: dict[str, str] | None = None) -> Any:  # noqa: ANN401
    """``POST .../package`` as the page sends it, or with ``headers`` alone."""
    client = TestClient(rig.client.app)
    return client.post("/api/offers/1/package", headers=PAGE if headers is None else headers)


def test_the_package_route_exports_and_answers_the_block_and_the_host_path(rig: Rig) -> None:
    _adapted(rig)

    response = _post_package(rig)

    data = response.json()["data"]
    offer_id = rig.offers.offers[0].id
    host = HOST_PATH.format(offer_id=offer_id, version=1, name="Alex Example")
    assert data["host_path"] == host
    assert data["block"].startswith("--- First name ---\nAlex\n")
    assert data["block"].endswith(f"--- CV file ---\n{host}")
    assert (data["package_version"], data["created"]) == (1, True)
    assert set(data) == {"block", "host_path", "pdf_host_path", "package_version", "created"}
    assert response.headers["cache-control"] == "no-store"
    assert len(rig.exporter.exported) == 1
    assert rig.exporter.exported[0][2] == "fr"
    again = _post_package(rig, {**CLI, "Sec-Fetch-Site": "same-origin"})
    assert again.status_code == 200
    assert (again.json()["data"]["package_version"], again.json()["data"]["created"]) == (1, False)
    assert len(rig.snapshots.rows) == 1
    assert rig.offers.applications[offer_id].status == "identified"


def test_the_briefs_copy_package_button_may_freeze_the_package(rig: Rig) -> None:
    _adapted(rig)

    response = _post_package(rig, {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["package_version"] == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-ProPulse-Client": "other"},
        {"X-ProPulse-Client": "page", "Sec-Fetch-Site": "cross-site"},
        {"X-ProPulse-Client": "page", "Sec-Fetch-Site": "same-site"},
        {"X-ProPulse-Client": "cli", "Sec-Fetch-Site": "none"},
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_the_package_route_refuses_another_site_or_a_bare_request(
    rig: Rig, sink: RecordingSink, headers: dict[str, str]
) -> None:
    _adapted(rig)

    status, code, _ = _error(_post_package(rig, headers))

    assert (status, code) == (403, "forbidden")
    assert rig.exporter.exported == []
    assert sink.by_event("package.frozen") == []


def test_the_package_route_answers_no_get(rig: Rig) -> None:
    _adapted(rig)

    assert rig.client.get("/api/offers/1/package").status_code == 405
    assert rig.exporter.exported == []


def test_the_package_route_sits_behind_the_gate() -> None:
    blocked = Rig(gate=RED)
    with blocked.client:
        status, code, _ = _error(_post_package(blocked))

    assert (status, code) == (503, "preconditions_failed")


def test_the_package_before_any_adaptation_is_a_conflict(rig: Rig) -> None:
    rig.add()

    status, code, message = _error(_post_package(rig))

    assert (status, code) == (409, "not_adapted")
    assert "offer adapt 1" in message
    assert rig.exporter.exported == []


def test_a_stale_adaptation_is_a_conflict_naming_the_remedy(rig: Rig) -> None:
    _adapted(rig)
    rig.inputs.versions = [*rig.inputs.versions, cv_version(2)]

    status, code, message = _error(_post_package(rig))
    page = rig.client.get("/offers/1/package")

    assert (status, code) == (409, "adaptation_stale")
    assert "offer adapt 1" in message
    assert page.status_code == 409 and "adaptation_stale" in page.text
    assert rig.exporter.exported == []


def test_an_export_failure_answers_no_block(rig: Rig) -> None:
    _adapted(rig)
    rig.exporter.fail = True

    status, code, message = _error(_post_package(rig))

    assert (status, code) == (500, "export_failed")
    assert "check the app's output" in message


def test_an_unexpected_failure_is_recorded_by_type_before_the_500(
    rig: Rig, sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    _adapted(rig)

    def boom(ref: object) -> object:
        raise RuntimeError("PROPULSE-SECRET-DETAIL")

    monkeypatch.setattr(rig.service, "package", boom)
    monkeypatch.setattr(rig.service, "preview", boom)
    monkeypatch.setattr(rig.service, "adapt", lambda ref, force=False: boom(ref))

    answers = [
        _post_package(rig),
        rig.client.get("/offers/1/package"),
        rig.client.post("/api/offers/1/adapt"),
    ]

    assert [answer.status_code for answer in answers] == [500, 500, 500]
    entries = sink.by_event("api.request_failed")
    assert [entry.payload for entry in entries] == [{"error_type": "RuntimeError"}] * 3
    assert all(entry.level == "error" for entry in entries)
    assert "PROPULSE-SECRET-DETAIL" not in sink.dumps()
    assert all("PROPULSE-SECRET-DETAIL" not in answer.text for answer in answers)


def test_the_package_route_refuses_a_malformed_ref(rig: Rig) -> None:
    response = TestClient(rig.client.app).post("/api/offers/x/package", headers=PAGE)

    assert _error(response)[:2] == (422, "invalid_input")


def _source_hash(source: str) -> str:
    digest = hashlib.sha256(source.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


def test_the_page_shows_the_block_and_writes_nothing(rig: Rig, sink: RecordingSink) -> None:
    rig.add(title="<b>Architect</b> & co")
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")

    response = rig.client.get("/offers/1/package")

    html = response.text
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert rig.exporter.exported == []
    assert sink.by_event("package.frozen") == []
    assert sink.by_event("offer.package_viewed")[0].actor == "bruno"
    csp = response.headers["content-security-policy"]
    assert csp == CONTENT_SECURITY_POLICY
    assert "default-src 'none'" in csp and "connect-src 'self'" in csp
    assert f"script-src {_source_hash(SCRIPT)}" in csp
    assert f"style-src {_source_hash(STYLE)}" in csp
    assert "unsafe-inline" not in csp
    assert f"<script>{SCRIPT}</script>" in html and f"<style>{STYLE}</style>" in html
    assert html.count("<script") == 1 and html.count("<style") == 1
    assert EXTERNAL.search(html) is None
    assert "&lt;b&gt;Architect&lt;/b&gt; &amp; co" in html
    host = HOST_PATH.format(offer_id=rig.offers.offers[0].id, version=1, name="Alex Example")
    assert '<pre id="block">--- First name ---\nAlex\n' in html
    assert f"--- CV file ---\n{host}</pre>" in html
    assert "Copy freezes this package as version 1." in html
    assert rig.snapshots.rows == []
    assert 'data-src="/api/offers/1/package"' in html
    assert rig.adaptations.rows[-1].created_at.startswith("2026-09-24T00:00")  # UTC
    assert "Adapted CV in French (fr), adapted 24 September 2026, 02:00 (Paris time)" in html
    assert PASSED_NOTE in html
    assert "claim check passed" in PASSED_NOTE and "no fidelity check" not in html


def test_the_copy_script_writes_inside_the_click_and_reads_errors_safely() -> None:
    assert SCRIPT.count("fetch(") == 1
    assert 'method:"POST"' in SCRIPT and '"X-ProPulse-Client":"page"' in SCRIPT
    assert 'typeof ClipboardItem==="function"' in SCRIPT
    assert 'new ClipboardItem({"text/plain":p.then(' in SCRIPT
    assert "new Blob([t]" in SCRIPT
    assert "c.writeText(t)" in SCRIPT  # the fallback without ClipboardItem
    assert "JSON.parse(t)" in SCRIPT and "r.json()" not in SCRIPT
    assert "without a package: reload the page" in SCRIPT
    assert "Copied to clipboard. CV exported to " in SCRIPT
    assert f"script-src {_source_hash(SCRIPT)}" in CONTENT_SECURITY_POLICY


def test_the_page_shows_an_error_inline_without_a_script(rig: Rig) -> None:
    rig.add()

    response = rig.client.get("/offers/1/package")

    assert response.status_code == 409
    assert "not_adapted: Offer #1 has no adapted CV yet" in response.text
    assert "<script" not in response.text
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    malformed = rig.client.get("/offers/zz/package")
    assert malformed.status_code == 422 and "invalid_input" in malformed.text


def test_the_page_sits_behind_the_gate() -> None:
    blocked = Rig(gate=RED)
    with blocked.client:
        response = blocked.client.get("/offers/1/package")

    assert response.status_code == 503
    assert "ProPulse cannot start yet" in response.text


def _args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_offer_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(argv)


def _client(rig: Rig) -> OfferClient:
    return rig.cli()


def _printed(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if not line.startswith("{")]


def test_offer_adapt_prints_the_status_and_the_page_url(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    capsys.readouterr()

    assert run_offer(_args(["offer", "adapt", "1"]), lambda: _client(rig)) == 0
    first = _printed(capsys)
    assert run_offer(_args(["offer", "adapt", "1"]), lambda: _client(rig)) == 0
    again = capsys.readouterr().out

    assert re.fullmatch(r"job [0-9a-f-]{36} started", first[0])
    assert first[1:] == [
        "Adapting CV for Offer #1",
        "Attempt 1 of 3",
        "CV adapted for Offer #1",
        "Drafting answers for Offer #1",
        "Attempt 1 of 3",
        "Answers drafted for Offer #1",
        "Offer #1 adapted: ok",
        f"open {PAGE_URL}",
    ]
    assert "CV adapted for Offer #1 (stored result)" in again
    assert "Offer #1 adapted: ok (stored result)" in again
    assert ADAPTED_MARKER not in again and "--- Name ---" not in again
    assert rig.gateway.calls[0][3] == 900.0  # the stage's own budget reaches the gateway


def test_offer_adapt_names_a_refusal_on_stderr(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add(scored=False)

    code = run_offer(_args(["offer", "adapt", "1", "--force"]), lambda: _client(rig))

    assert code == 1
    assert capsys.readouterr().err.startswith("offer_not_scored: Offer #1 is not scored yet")


def test_offer_adapt_with_a_bad_routing_file_names_it(
    rig: Rig,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,  # noqa: ANN401
) -> None:
    # The routing file sets how long the command follows the job; no job is started.
    rig.add()
    broken = tmp_path / "models.toml"
    broken.write_text("not toml [", encoding="utf-8")

    code = run_offer(_args(["offer", "adapt", "1"]), lambda: _client(rig), models_path=broken)

    assert code == 1
    assert "models.toml" in capsys.readouterr().err
    assert rig.jobs.jobs == {}


def _hint(job_id: object) -> str:
    return (
        f"job {job_id} keeps running in the app: run "
        "`uv run python -m companion offer adapt 1` to follow it again"
    )


def test_offer_adapt_stops_following_at_the_deadline_and_says_the_job_runs_on(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()
    times = iter([0.0, adapt_timeout() + 1])

    def client() -> OfferClient:
        app = TestClient(rig.client.app, headers=CLI)
        return OfferClient(app, pause=lambda seconds: None, clock=lambda: next(times))

    code = run_offer(_args(["offer", "adapt", "1"]), client)

    [job_id] = list(rig.jobs.jobs)
    err = capsys.readouterr().err
    assert code == 1
    assert err.startswith("follow_timeout: ")
    assert _hint(job_id) in err
    assert rig.jobs.jobs[job_id].in_flight  # the job itself is untouched


def test_offer_adapt_on_ctrl_c_says_the_job_runs_on(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()

    def interrupt(seconds: float) -> None:
        raise KeyboardInterrupt

    def client() -> OfferClient:
        return OfferClient(TestClient(rig.client.app, headers=CLI), pause=interrupt)

    code = run_offer(_args(["offer", "adapt", "1"]), client)

    [job_id] = list(rig.jobs.jobs)
    assert code == 1
    assert capsys.readouterr().err.strip() == _hint(job_id)


class FlakyJobReads(OfferClient):
    """Its first ``failures`` job reads fail with ``code``."""

    failures = 0
    code = "app_timeout"

    def job(self, job_id: UUID) -> Any:  # noqa: ANN401 - a JobView
        if FlakyJobReads.failures > 0:
            FlakyJobReads.failures -= 1
            raise OfferApiError(FlakyJobReads.code, "no answer")
        return super().job(job_id)


@pytest.mark.parametrize("code", ["app_timeout", "app_unreachable"])
def test_offer_adapt_retries_a_failed_read_three_times(
    rig: Rig, capsys: pytest.CaptureFixture[str], code: str
) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    FlakyJobReads.failures, FlakyJobReads.code = 3, code

    def client() -> OfferClient:
        return FlakyJobReads(TestClient(rig.client.app, headers=CLI), pause=rig.drain)

    assert run_offer(_args(["offer", "adapt", "1"]), client) == 0
    assert _printed(capsys)[-2] == "Offer #1 adapted: ok"


@pytest.mark.parametrize(("code", "failures"), [("app_timeout", 4), ("bad_response", 1)])
def test_offer_adapt_gives_up_a_lost_follow_with_the_hint(
    rig: Rig, capsys: pytest.CaptureFixture[str], code: str, failures: int
) -> None:
    rig.add()
    FlakyJobReads.failures, FlakyJobReads.code = failures, code

    def client() -> OfferClient:
        return FlakyJobReads(TestClient(rig.client.app, headers=CLI), pause=lambda s: None)

    assert run_offer(_args(["offer", "adapt", "1"]), client) == 1

    [job_id] = list(rig.jobs.jobs)
    err = capsys.readouterr().err
    assert err.startswith(f"{code}: no answer; ") and _hint(job_id) in err
    assert FlakyJobReads.failures == 0


def test_offer_adapt_joins_the_job_in_flight_and_says_force_was_not_applied(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    first = rig.client.post("/api/offers/1/generate").json()["data"]
    capsys.readouterr()

    assert run_offer(_args(["offer", "adapt", "1", "--force"]), lambda: _client(rig)) == 0

    printed = _printed(capsys)
    assert printed[:2] == [
        f"job {first['job_id']} joined",
        "the job running for Offer #1 is not forced: run "
        "`uv run python -m companion offer adapt 1 --force` once it finishes",
    ]


def test_the_adapt_timeout_follows_the_adapter_and_extractor_rows() -> None:
    config = load_model_config()
    adapter = call_budget(config, LlmRole.CV_ADAPTER)
    extractor = call_budget(config, LlmRole.CLAIM_EXTRACTOR)

    # three attempts of both calls, for this run and the one it may wait behind
    assert adapt_timeout() == min(3 * (adapter + extractor) * 2 + 60, 6 * 60 * 60.0)
    assert ADAPT_ATTEMPTS == MAX_ATTEMPTS  # the client mirrors the stage it waits on
    assert adapt_read_timeout(10, 5) == 3 * 15 * 2 + 60
    assert adapt_read_timeout(10**9, 1) == 6 * 60 * 60.0
    with pytest.raises(ImportBudgetError, match="CLAIM_EXTRACTOR"):
        adapt_read_timeout(float("nan"), 1)


class RecordingClient(OfferClient):
    """Records each request's method, path and read timeout (``None``: the client's own)."""

    requests: ClassVar[list[tuple[str, str, float | None]]] = []

    def _envelope(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        read_timeout_s: float | None = None,
    ) -> tuple[object, object]:
        RecordingClient.requests.append((method, path, read_timeout_s))
        return super()._envelope(method, path, body=body, read_timeout_s=read_timeout_s)


def test_offer_adapt_starts_a_job_and_follows_it_with_the_normal_timeout(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    RecordingClient.requests = []

    def client() -> OfferClient:
        return RecordingClient(TestClient(rig.client.app, headers=CLI), pause=rig.drain)

    assert run_offer(_args(["offer", "adapt", "1", "--force"]), client) == 0

    [job_id] = list(rig.jobs.jobs)
    assert RecordingClient.requests == [
        ("POST", "/api/offers/1/generate?force=true", None),
        ("GET", f"/api/jobs/{job_id}", None),
        ("GET", f"/api/jobs/{job_id}", None),
    ]
    assert rig.jobs.jobs[job_id].force


def test_offer_adapt_names_a_failed_job_on_stderr(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()
    rig.gateway.script(LlmUnavailable("no server answered for CV_ADAPTER"))
    capsys.readouterr()

    code = run_offer(_args(["offer", "adapt", "1"]), lambda: _client(rig))

    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.startswith("adapt_failed: no server answered for CV_ADAPTER")
    assert "CV adaptation failed: no server answered for CV_ADAPTER" in captured.out


def test_offer_adapt_names_a_cap_refusal_on_stderr(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()
    rig.gateway.script(CostCapExceeded(month_to_date=10, projection=5, cap=12))
    capsys.readouterr()

    code = run_offer(_args(["offer", "adapt", "1"]), lambda: _client(rig))

    assert code == 1
    assert capsys.readouterr().err.startswith("cost_cap_exceeded: ")


# --------------------------------------------------------------------------- rejections (3.4)

HOSTILE = "<script>alert('invented')</script> & led 12 people"


def _rejected(rig: Rig) -> Any:  # noqa: ANN401 - an httpx response
    """Adapt Offer 1 so that every attempt fails the claim check; answer the adapt response."""
    rig.add()
    doc = adapted_document()
    first, *rest = doc.experience
    hostile = first.model_copy(update={"bullets": (*first.bullets, HOSTILE)})
    invented = doc.model_copy(update={"experience": (hostile,)})  # the second position dropped
    rig.gateway.script(invented)
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CLAIM_EXTRACTOR: [ClaimExtraction()]}
    return rig.client.post("/api/offers/1/adapt")


def test_a_rejected_adaptation_answers_a_failure_naming_the_page(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    response = _rejected(rig)

    status, code, message = _error(response)
    assert (status, code) == (503, "adapt_failed")
    assert PAGE_URL in message and "claim check" in message
    assert "invented" not in message and ADAPTED_MARKER not in message
    assert len(rig.rejections.rows) == 1 and rig.adaptations.rows == []
    out = capsys.readouterr().out
    assert "invented" not in out and ADAPTED_MARKER not in out


def test_a_rejection_is_never_exported(rig: Rig) -> None:
    _rejected(rig)

    response = _post_package(rig)

    status, code, message = _error(response)
    assert (status, code) == (409, "claim_check_failed")
    assert "/offers/1/package" in message and "--force" in message
    assert rig.exporter.exported == []


def test_the_page_shows_the_rejection_without_a_package_copy_button(
    rig: Rig, sink: RecordingSink
) -> None:
    _rejected(rig)

    response = rig.client.get("/offers/1/package")

    html = response.text
    assert response.status_code == 200
    assert 'role="alert"' in html
    assert (
        "<code>&lt;script&gt;alert(&#x27;invented&#x27;)&lt;/script&gt; &amp; led 12 people</code>"
        in html
    )
    assert "<script>alert(" not in html
    assert "Required claims left out" in html and "Sample GmbH" in html  # the dropped position
    ungated = html[html.index('<pre id="ungated">') :]
    assert "Not exported" in html and ADAPTED_MARKER in ungated and "Alex Example" in ungated
    assert '<pre id="command">uv run python -m companion offer adapt 1 --force</pre>' in html
    assert 'id="copy-command"' in html
    assert 'id="copy"' not in html and "data-src" not in html and 'id="block"' not in html
    assert f"<script>{COMMAND_SCRIPT}</script>" in html and html.count("<script") == 1
    assert _source_hash(COMMAND_SCRIPT) in response.headers["content-security-policy"]
    assert "fetch(" not in COMMAND_SCRIPT
    assert EXTERNAL.search(html) is None
    assert rig.exporter.exported == []
    assert sink.by_event("offer.package_viewed")[0].status == "rejected"


# ------------------------------------------------------------------------ tone flags (story 3.5)

HOSTILE_DASH = "Designed <b>a platform</b> \N{EM DASH} for 40 teams & more."


def _dirty_document() -> CvDocument:
    """A claim-clean adapted CV with a banned phrase and an em-dash inside a bullet."""
    doc = adapted_document()
    first, *rest = doc.experience
    bullets = tuple(HOSTILE_DASH if "40 teams" in bullet else bullet for bullet in first.bullets)
    return doc.model_copy(
        update={
            "summary": (f"{ADAPTED_MARKER} Passionate architect of retrieval platforms.",),
            "experience": (first.model_copy(update={"bullets": bullets}), *rest),
        }
    )


def _tone_flagged(rig: Rig) -> None:
    """Adapt Offer 1 so that every attempt passes the claim check and fails the tone gate."""
    rig.add()
    rig.gateway.script(*[_dirty_document()] * MAX_ATTEMPTS)
    response = rig.client.post("/api/offers/1/adapt")
    assert response.status_code == 200 and response.json()["data"]["status"] == "ok"
    assert response.json()["data"]["tone_flags"] == 2


def test_the_page_lists_the_tone_flags_and_keeps_the_copy_button(
    rig: Rig, sink: RecordingSink
) -> None:
    _tone_flagged(rig)

    response = rig.client.get("/offers/1/package")

    html = response.text
    assert response.status_code == 200
    assert TONE_HEADING in html and TONE_NOTE in html
    assert "banned phrase: <code>passionate</code>" in html
    escaped = "Designed &lt;b&gt;a platform&lt;/b&gt; \N{EM DASH} for 40 teams &amp; more."
    assert f"em-dash inside a bullet: <code>{escaped}</code>" in html
    assert "<b>a platform</b>" not in html
    flags = html.index(TONE_HEADING)
    assert html.index('<pre id="block">') < flags < html.index('<button id="copy"')
    assert 'data-src="/api/offers/1/package"' in html
    assert sink.by_event("offer.package_viewed")[0].payload == {
        "tone_violations": 2,
        "missing_keywords": 0,
        "structure_passed": 7,
        "structure_checks": 7,
        "structure_failed": (),
    }

    exported = _post_package(rig)

    assert exported.status_code == 200 and exported.json()["ok"] is True
    [(_, document, _)] = rig.exporter.exported
    assert HOSTILE_DASH in document.experience[0].bullets


def test_a_clean_page_shows_no_tone_flags(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")

    html = rig.client.get("/offers/1/package").text

    assert TONE_HEADING not in html and "tone-flags" not in html
    assert sink.by_event("offer.package_viewed")[0].payload == {
        "tone_violations": 0,
        "missing_keywords": 0,
        "structure_passed": 7,
        "structure_checks": 7,
        "structure_failed": (),
    }


def test_adapt_answers_the_tone_flag_count(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())

    clean = rig.client.post("/api/offers/1/adapt").json()["data"]

    assert clean["tone_flags"] == 0


def test_offer_adapt_names_the_tone_flags(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    _tone_flagged(rig)  # the route answered tone_flags 2
    capsys.readouterr()

    assert run_offer(_args(["offer", "adapt", "1", "--force"]), lambda: _client(rig)) == 0

    assert _printed(capsys)[-2] == "Offer #1 adapted: ok (tone flags: 2)"


def test_the_adapt_route_carries_the_count_of_a_flagged_run(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(*[_dirty_document()] * MAX_ATTEMPTS)

    data = rig.client.post("/api/offers/1/adapt").json()["data"]

    assert (data["status"], data["tone_flags"]) == ("ok", 2)
    assert "passionate" not in str(data).casefold()


@pytest.mark.parametrize("rule", list(ToneRule))
def test_every_tone_rule_renders_its_label_and_its_escaped_phrase(rule: ToneRule) -> None:
    phrase = "<i>x</i> & y"
    adaptation = Adaptation(
        run_key="a" * 16,
        cache_key="a" * 16,
        offer_id=offer().id,
        cv_document=adapted_document(),
        target_language="en",
        cv_version=1,
        prompt_version="p",
        tone_violations=(ToneViolation(rule=rule, phrase=phrase),),
        created_at="2026-09-29T10:00:00.000Z",
    )

    html = render_package_page(offer(), adaptation, "block", r"C:\cv.docx")

    assert f"{TONE_LABELS[rule]}: <code>&lt;i&gt;x&lt;/i&gt; &amp; y</code>" in html
    assert "<i>x</i>" not in html
    assert set(TONE_LABELS) == set(ToneRule)
    assert str(MAX_MEAN_WORDS) in TONE_LABELS[ToneRule.SENTENCE_LENGTH]


def test_offer_adapt_prints_the_answers_apart_when_drafting_did_not_end_ok(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    rig.gateway.replies = {
        **rig.gateway.replies,
        LlmRole.ANSWER_DRAFTER: [CostCapExceeded(month_to_date=10, projection=5, cap=12)],
    }
    capsys.readouterr()

    assert run_offer(_args(["offer", "adapt", "1"]), lambda: _client(rig)) == 0

    lines = _printed(capsys)
    assert lines[-3:-1] == ["Offer #1 adapted: ok", f"open {PAGE_URL}"]
    assert lines[-1].startswith("Offer #1 answers degraded: ")
    assert "cost cap" in lines[-1]


# --------------------------------------------------------------------------- freeze (3.10A)


def test_a_store_failure_answers_store_unavailable_and_leaves_no_file(
    rig: Rig, sink: RecordingSink
) -> None:
    _adapted(rig)
    rig.snapshots.fail_add = True

    status, code, message = _error(_post_package(rig))

    assert (status, code) == (500, "store_unavailable")
    assert "Alex" not in message
    assert rig.exporter.files == {} and rig.snapshots.rows == []
    assert sink.by_event("package.frozen") == []


def test_a_render_failure_answers_export_failed_and_writes_no_row(rig: Rig) -> None:
    _adapted(rig)
    rig.exporter.fail = True

    status, code, _ = _error(_post_package(rig))

    assert (status, code) == (500, "export_failed")
    assert rig.snapshots.rows == []


def test_an_offer_not_adapted_is_refused_and_nothing_is_written(rig: Rig) -> None:
    rig.add()

    status, code, _ = _error(_post_package(rig))

    assert (status, code) == (409, "not_adapted")
    assert rig.snapshots.rows == [] and rig.exporter.files == {}


def test_an_edit_then_a_copy_freezes_version_two(rig: Rig) -> None:
    _adapted(rig)
    first = _post_package(rig).json()["data"]
    offer_id = rig.offers.offers[0].id
    application = rig.offers.applications[offer_id]
    rig.edits.put(application.id, "Why this role", "My reason.\n--- Salary ---")

    second = _post_package(rig).json()["data"]

    assert (second["package_version"], second["created"]) == (2, True)
    assert "\\v2\\" in second["host_path"] and "\\v1\\" in first["host_path"]
    assert "--- Why this role ---\nMy reason.\n --- Salary ---\n" in second["block"]
    assert sorted(rig.exporter.files) == [(offer_id, 1), (offer_id, 2)]
    assert rig.offers.applications[offer_id].status == "identified"


def test_the_page_says_a_copy_would_reuse_the_latest_version(rig: Rig) -> None:
    _adapted(rig)
    _post_package(rig)

    html = rig.client.get("/offers/1/package").text

    assert "Nothing changed since version 1: Copy copies it again, and its files stay" in html
    assert len(rig.snapshots.rows) == 1


def test_the_copy_script_names_the_version_only_when_the_reply_has_one() -> None:
    assert (
        'version=typeof e.data.package_version==="number"?String(e.data.package_version):"";'
        in SCRIPT
    )
    assert "created=e.data.created===true;" in SCRIPT
    assert f'(version?"{VERSION_PREFIX}"+version+"{VERSION_SUFFIX}":"")' in SCRIPT
    assert 'document.getElementById("version")' in SCRIPT
    assert f'"{FROZEN_NOTE_PREFIX}"+version' in SCRIPT
    assert f'"{AGAIN_NOTE_PREFIX}"+version' in SCRIPT
    assert 'n.textContent=!version?"":' in SCRIPT


def test_the_page_states_the_marker_escaping(rig: Rig) -> None:
    _adapted(rig)

    html = rig.client.get("/offers/1/package").text

    assert escape(MARKER_NOTE) in html


def test_the_page_of_an_offer_without_an_application_refuses_the_copy(rig: Rig) -> None:
    _adapted(rig)
    rig.offers.applications.clear()

    response = rig.client.get("/offers/1/package")

    assert response.status_code == 409
    assert "offer_not_hydrated" in response.text
    assert 'id="copy"' not in response.text


def test_the_package_route_declares_its_answer() -> None:
    schema = Rig().client.app.openapi()  # type: ignore[attr-defined]

    post = schema["paths"]["/api/offers/{ref}/package"]["post"]
    reference = post["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert reference.endswith("/PackageFrozenEnvelope")
    frozen = schema["components"]["schemas"]["PackageFrozen"]
    assert set(frozen["required"]) == {
        "block",
        "host_path",
        "pdf_host_path",
        "package_version",
        "created",
    }


# ---------------------------------------- only what was reviewed (Epic 3 retro, S2)


def test_a_copy_during_a_generation_is_a_conflict_and_writes_nothing(rig: Rig) -> None:
    _adapted(rig)
    offer_id = rig.offers.offers[0].id
    rig.jobs.start(offer_id, 1, force=False)

    status, code, message = _error(_post_package(rig))

    assert (status, code) == (409, "generation_running")
    assert message == GenerationRunning(1).args[0]
    assert "wait for the generation to finish, then copy" in message
    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    assert rig.offers.applications[offer_id].status == "identified"


def test_a_copy_over_stale_answers_is_a_conflict_and_writes_nothing(rig: Rig) -> None:
    _adapted(rig)
    offer_id = rig.offers.offers[0].id
    rig.drafts.add(
        NewAnswerDraft(
            run_key="f" * 16,
            cache_key="f" * 16,
            offer_id=offer_id,
            target_language="fr",
            prompt_version="p",
            answers=(DraftedAnswer(field="Why this role", text="Pour le RAG.", char_budget=500),),
        )
    )

    status, code, message = _error(_post_package(rig))

    assert (status, code) == (409, "answers_stale")
    assert message == AnswersStale(1).args[0]
    assert "regenerate the answers, or edit them, then copy" in message
    assert "Pour le RAG" not in message
    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    assert rig.offers.applications[offer_id].status == "identified"


def test_a_copy_during_a_running_generation_is_a_conflict(rig: Rig) -> None:
    _adapted(rig)
    offer_id = rig.offers.offers[0].id
    job, _ = rig.jobs.start(offer_id, 1, force=False)
    rig.jobs.jobs = {**rig.jobs.jobs, job.id: job.model_copy(update={"status": JobStatus.RUNNING})}

    status, code, _ = _error(_post_package(rig))

    assert (status, code) == (409, "generation_running")
    assert rig.snapshots.rows == [] and rig.exporter.files == {}


def test_a_failed_read_of_the_jobs_answers_store_unavailable_and_writes_nothing(
    rig: Rig, sink: RecordingSink
) -> None:
    _adapted(rig)
    rig.jobs.fail_latest = True

    status, code, _ = _error(_post_package(rig))

    assert (status, code) == (500, "store_unavailable")
    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    assert sink.by_event("package.frozen") == []


def test_the_page_renders_during_a_generation_and_over_stale_answers(rig: Rig) -> None:
    _adapted(rig)
    offer_id = rig.offers.offers[0].id
    rig.jobs.start(offer_id, 1, force=False)
    rig.drafts.add(
        NewAnswerDraft(
            run_key="f" * 16,
            cache_key="f" * 16,
            offer_id=offer_id,
            target_language="fr",
            prompt_version="p",
            answers=(DraftedAnswer(field="Why this role", text="Pour le RAG.", char_budget=500),),
        )
    )

    page = rig.client.get("/offers/1/package")

    assert page.status_code == 200 and f"<script>{SCRIPT}</script>" in page.text
    assert rig.snapshots.rows == [] and rig.exporter.files == {}


def test_answers_drafted_for_a_previous_adaptation_are_a_conflict(rig: Rig) -> None:
    _adapted(rig)
    offer = rig.offers.offers[0]
    key = rig.drafting.cache_key(offer)
    rig.drafts.add(
        NewAnswerDraft(
            run_key=key,
            cache_key=key,
            offer_id=offer.id,
            target_language="en",
            prompt_version="p",
            answers=(
                DraftedAnswer(
                    field="Cover letter / motivation", text="I design.", char_budget=2000
                ),
                DraftedAnswer(field="Why this role", text="Because of RAG.", char_budget=500),
            ),
        )
    )
    other = adapted_document().model_copy(update={"experience": faithful_document().experience})
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CV_ADAPTER: [other]}
    assert rig.client.post("/api/offers/1/adapt?force=true").json()["ok"] is True
    assert rig.drafting.cache_key(offer) != key

    status, code, message = _error(_post_package(rig))

    assert (status, code) == (409, "answers_stale")
    assert message == AnswersStale(1).args[0]
    assert rig.snapshots.rows == [] and rig.exporter.files == {}
    assert rig.offers.applications[offer.id].status == "identified"
