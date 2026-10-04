"""Story 4.1 acceptance: ``offer ensemble N`` through the composed app, on a scripted gateway.

The app is booted by ``main`` on a real keyed store in ``tmp_path``; the gateway answers by
role, and records every call's role, schema and budget.
"""

import io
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
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import ADAPTER_ROLES
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.scoring import ScorerOutput
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.boot import CLI_HEADERS, BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE, NoRefusals
from tests.fixtures.cv.persona import faithful_document

EXAMPLE = Path(__file__).resolve().parents[2] / "criteria.example.toml"
OFFER_TEXT = "PROPULSE-OFFER-4-1: We build RAG platforms for the Paris office."
WAIT_S = 10.0


class Gateway:
    """Answers by role; records each call's role, schema and budget."""

    def __init__(self) -> None:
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
            return schema.model_validate(adapted_document().model_dump())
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


def test_offer_ensemble_reports_three_candidates_from_three_ensemble_calls(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway()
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

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    assert seen["code"] == 0
    assert "3 candidates, 0 dropped" in seen["out"]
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
