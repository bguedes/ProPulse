"""Stories 4.1 to 4.3 acceptance: ``offer ensemble N`` through the composed app.

The app is booted by ``main`` on a real keyed store in ``tmp_path``; the gateway answers by
role, and records every call's role, schema and budget. Its extractor pairs every item of a
candidate with the claims it restates, except the invented bullet, so a candidate carrying it
is discarded by the real claim gate. Its Judge scores the candidates its messages carry and
picks ``recruiter`` when it is there; the run is stored, and read back by the latest route.
"""

import io
import json
import shutil
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from propulse import main as entry
from propulse.api.offer_client import OfferClient
from propulse.config.models import call_budget, load_model_config
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import ADAPTER_ROLES
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.scoring import ScorerOutput
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.boot import CLI_HEADERS, BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE, NoRefusals
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.ensemble import (
    INVENTED,
    RATIONALE,
    decision_for,
    invented_document,
    judged_adapters,
    unsupported,
)

EXAMPLE = Path(__file__).resolve().parents[2] / "criteria.example.toml"
OFFER_TEXT = "PROPULSE-OFFER-4-1: We build RAG platforms for the Paris office."
WAIT_S = 10.0
ENSEMBLE = "/api/offers/1/ensemble"
LATEST = "/api/offers/1/ensemble/latest"
SCORES = ("keyword_recall", "narrative_coherence", "tone_alignment", "section_header_regularity")


class Gateway:
    """Answers by role; records each call's role, schema and budget.

    ``documents`` replaces an adapter role's answer.
    """

    def __init__(self, documents: dict[LlmRole, CvDocument] | None = None) -> None:
        self.documents = documents or {}
        self.calls: list[tuple[LlmRole, type[BaseModel], float]] = []
        self.meter = NoRefusals()
        self._lock = threading.Lock()

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        with self._lock:
            self.calls.append((role, schema, timeout_s))
        if role is LlmRole.CV_IMPORTER:
            return schema.model_validate(faithful_document().model_dump())
        if role in ADAPTER_ROLES.values():
            document = self.documents.get(role, adapted_document())
            return schema.model_validate(document.model_dump())
        if role is LlmRole.CLAIM_EXTRACTOR:
            extraction: ClaimExtraction = unsupported(messages)
            return schema.model_validate(extraction.model_dump())
        if role is LlmRole.JUDGE:
            decision = decision_for(judged_adapters(messages))
            return schema.model_validate(decision.model_dump(mode="json"))
        answer = ScorerOutput(
            score=90,
            rationale="Strong RAG fit.",
            matched=("RAG",),
            missed=(),
            required_languages=("en",),
            offer_language="en",
        )
        return schema.model_validate(answer.model_dump())

    def close(self) -> None:
        return None


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    green_gate_env(monkeypatch, tmp_path)
    monkeypatch.delenv("PROPULSE_SCORE_THRESHOLD", raising=False)
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")
    return tmp_path


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, text: bytes = b"") -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text), encoding="utf-8"))
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(app)))


def _wait_scored(app: FastAPI) -> dict[str, Any]:
    client = TestClient(app)
    deadline = time.monotonic() + WAIT_S
    while True:
        found: dict[str, Any] = client.get("/api/offers/1").json()["data"]
        if "score" in found or time.monotonic() > deadline:
            return found
        time.sleep(0.02)


def _ensemble_through_the_app(
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    post_again: bool = False,
) -> dict[str, Any]:
    """Boot the app on ``gateway``, import the CV, add and score Offer #1, then run the CLI.

    The latest stored run is read back after it; with ``post_again``, the route is called once
    more and the latest run read back again.
    """
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: gateway)
    seen: dict[str, Any] = {}

    def body(app: FastAPI) -> None:
        client = TestClient(app, headers=CLI_HEADERS)
        draft = client.post("/api/cv/import").json()["data"]["draft_id"]
        assert client.post(f"/api/cv/import/{draft}/confirm").status_code == 200
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        argv = ["offer", "add", "--url", "https://jobs.example.com/1", "--title", "Architect"]
        assert _cli(app, [*argv, "--company", "Example"], monkeypatch, OFFER_TEXT.encode()) == 0
        assert "score" in _wait_scored(app)
        capsys.readouterr()
        seen["code"] = _cli(app, ["offer", "ensemble", "1"], monkeypatch)
        seen["out"] = capsys.readouterr().out
        seen["latest"] = client.get(LATEST).json()["data"]
        if post_again:
            seen["posted"] = client.post(ENSEMBLE).json()["data"]
            seen["latest_after"] = client.get(LATEST).json()["data"]
            capsys.readouterr()
            seen["latest_code"] = _cli(app, ["offer", "ensemble", "1", "--latest"], monkeypatch)
            seen["latest_out"] = capsys.readouterr().out
        capsys.readouterr()

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK
    return seen


def test_offer_ensemble_reports_three_candidates_from_three_ensemble_calls(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway()

    seen = _ensemble_through_the_app(gateway, monkeypatch, capsys)

    assert seen["code"] == 0
    assert "3 kept, 0 discarded, 0 dropped" in seen["out"]
    assert "Status: ok" in seen["out"]
    for adapter in ("ats", "recruiter", "balanced"):
        assert f"  {adapter}" in seen["out"]
    assert ADAPTED_MARKER not in seen["out"]
    ensemble = [call for call in gateway.calls if call[0] in ADAPTER_ROLES.values()]
    assert sorted(role for role, _, _ in ensemble) == sorted(ADAPTER_ROLES.values())
    routing = load_model_config()
    for role, schema, budget in ensemble:
        assert schema is CvDocument  # the CV_ADAPTER shape
        assert budget == call_budget(routing, role)
    assert not any(role is LlmRole.CV_ADAPTER for role, _, _ in gateway.calls)
    extractions = [call for call in gateway.calls if call[0] is LlmRole.CLAIM_EXTRACTOR]
    assert len(extractions) == 3  # every candidate gated, once
    assert all(schema is ClaimExtraction for _, schema, _ in extractions)
    assert {budget for _, _, budget in extractions} == {
        call_budget(routing, LlmRole.CLAIM_EXTRACTOR)
    }


def test_a_fabricating_recruiter_is_discarded_by_claims_and_audited_once(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway({LlmRole.ENSEMBLE_RECRUITER: invented_document()})

    seen = _ensemble_through_the_app(gateway, monkeypatch, capsys)

    assert seen["code"] == 0
    out = seen["out"]
    assert "2 kept, 1 discarded, 0 dropped" in out
    [recruiter] = [line for line in out.splitlines() if line.startswith("  recruiter")]
    assert "discarded" in recruiter and "by claims (fabricated:" in recruiter
    assert "Status: ok" in out
    assert INVENTED not in out and ADAPTED_MARKER not in out
    audit = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    [discarded] = [line for line in audit if line["event"] == "ensemble.candidate_discarded"]
    assert discarded["payload"]["adapter"] == "recruiter"
    assert discarded["payload"]["gates"] == ["claims"]
    [completed] = [line for line in audit if line["event"] == "ensemble.completed"]
    assert completed["status"] == "ok" and completed["payload"]["discarded"] == 1


def test_offer_ensemble_on_an_unknown_offer_is_refused_before_any_call(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway()
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: gateway)
    seen: dict[str, Any] = {}

    def body(app: FastAPI) -> None:
        seen["missing"] = _cli(app, ["offer", "ensemble", "9"], monkeypatch)
        seen["err"] = capsys.readouterr().err

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    assert seen["missing"] == 1
    assert seen["err"].startswith("offer_not_found: ")
    assert gateway.calls == []


def test_the_judge_picks_recruiter_and_the_stored_run_reads_back_unchanged(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway()

    seen = _ensemble_through_the_app(gateway, monkeypatch, capsys, post_again=True)

    assert seen["code"] == 0
    assert f"Winner: recruiter: {RATIONALE}" in seen["out"]
    assert "Status: ok" in seen["out"]
    latest = seen["latest"]
    assert latest["winner"] == "recruiter" and latest["status"] == "ok"
    assert [item["adapter"] for item in latest["survivors"]] == ["ats", "recruiter", "balanced"]
    for item in latest["survivors"]:
        assert all(isinstance(item[score], int) for score in SCORES)  # four scores each
        assert item["verdict"] and item["factual_preservation"] == "enforced"
        assert f"verdict: {item['verdict']}" in seen["out"]
    assert seen["latest_after"] == seen["posted"]  # read back as written, never recomputed
    assert seen["posted"]["run_id"] != latest["run_id"]  # each run is stored as its own
    assert seen["latest_code"] == 0  # --latest runs nothing: still two Judge calls below
    assert f"Winner: recruiter: {RATIONALE}" in seen["latest_out"]
    judged = [call for call in gateway.calls if call[0] is LlmRole.JUDGE]
    assert len(judged) == 2  # once per run, on the survivors only
    assert {budget for _, _, budget in judged} == {call_budget(load_model_config(), LlmRole.JUDGE)}
    assert ADAPTED_MARKER not in seen["out"] and RATIONALE not in _audit_text(seen["out"])
    audit = [json.loads(line) for line in seen["out"].splitlines() if line.startswith("{")]
    [scored] = [line for line in audit if line["event"] == "judge.scored"]
    assert scored["payload"]["run_id"] == latest["run_id"]  # audited once stored


def _audit_text(out: str) -> str:
    """The audit lines printed on stdout, joined."""
    return "\n".join(line for line in out.splitlines() if line.startswith("{"))
