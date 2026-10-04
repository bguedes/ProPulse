"""Story 4.6 acceptance: the user re-runs the Ensemble alone, through the composed app.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, with ``PROPULSE_ENSEMBLE``
set and every role on a local model (the Judge's hosted fallback is priced in the estimate).
``offer adapt 1`` runs a generation, whose Judge picks ``ats``, adopted. the user then overrules it
for ``balanced``, reads the estimate and re-runs from the overlay, the Judge now picking
``recruiter``: a new run is stored, no baseline adaptation is recomputed (no ``CV_ADAPTER``
call), recruiter's CV is adopted, and the earlier override does not carry over to the new run.
"""

import io
import json
import shutil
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
from propulse.domain.ensemble import ADAPTER_ROLES, EnsembleAdapter
from propulse.domain.llm import ChatMessage, LlmRole
from tests.fixtures.boot import CLI_HEADERS, BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE
from tests.fixtures.ensemble import decision_for, judged_adapters
from tests.unit.test_main_ensemble_generation import (
    EXAMPLE,
    OFFER_TEXT,
    WINNER_MARKER,
    Gateway,
    recruiter_document,
)

WAIT_S = 10.0
APP_HEADERS = {"X-ProPulse-Client": "app"}
ENSEMBLE = "/api/offers/1/ensemble"
ESTIMATE = "/api/offers/1/ensemble/estimate"
LATEST = "/api/offers/1/ensemble/latest"
OVERRIDE = "/api/offers/1/ensemble/override"


class SwitchingJudge(Gateway):
    """The 4.3b gateway, whose Judge picks ``winner``, switched between runs."""

    winner = EnsembleAdapter.ATS

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        if role is LlmRole.JUDGE:
            with self._lock:
                self.roles.append(role)
                self.calls.append((role, run_key))
                self._meter(role, run_key)
            decision = decision_for(judged_adapters(messages), winner=self.winner)
            return schema.model_validate(decision.model_dump(mode="json"))
        return super().complete(role, messages, schema, timeout_s, run_key=run_key)


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    green_gate_env(monkeypatch, tmp_path)
    monkeypatch.delenv("PROPULSE_SCORE_THRESHOLD", raising=False)
    monkeypatch.setenv("PROPULSE_ENSEMBLE", "1")
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")
    return tmp_path


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, text: bytes = b"") -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text), encoding="utf-8"))
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(app)))


def _wait_scored(app: FastAPI) -> None:
    client = TestClient(app)
    deadline = time.monotonic() + WAIT_S
    while "score" not in client.get("/api/offers/1").json()["data"]:
        assert time.monotonic() < deadline, "the Offer was never scored"
        time.sleep(0.02)


def _audited(printed: str, event: str) -> list[dict[str, Any]]:
    found = [json.loads(line) for line in printed.splitlines() if line.startswith("{")]
    return [line for line in found if line.get("event") == event]


def test_the_user_reruns_the_ensemble_alone_and_its_new_winner_is_adopted(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = SwitchingJudge({LlmRole.ENSEMBLE_RECRUITER: recruiter_document()})

    def build(settings: object, config: object, **wiring: Any) -> SwitchingJudge:  # noqa: ANN401
        gateway.ledger = wiring["ledger"]
        return gateway

    monkeypatch.setattr(entry, "build_gateway", build)
    seen: dict[str, Any] = {}

    def body(app: FastAPI) -> None:
        client = TestClient(app, headers=CLI_HEADERS)
        browser = TestClient(app, headers=APP_HEADERS)
        draft = client.post("/api/cv/import").json()["data"]["draft_id"]
        assert client.post(f"/api/cv/import/{draft}/confirm").status_code == 200
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        argv = ["offer", "add", "--url", "https://jobs.example.com/1", "--title", "Architect"]
        assert _cli(app, [*argv, "--company", "Example"], monkeypatch, OFFER_TEXT.encode()) == 0
        _wait_scored(app)
        assert _cli(app, ["offer", "adapt", "1"], monkeypatch) == 0
        first = browser.get(LATEST).json()["data"]
        seen["first"] = first
        chosen = browser.post(OVERRIDE, json={"run_id": first["run_id"], "adapter": "balanced"})
        assert chosen.status_code == 200, chosen.text
        seen["before"] = client.get("/api/offers/1/brief").json()["data"]["cv"]
        capsys.readouterr()
        seen["estimate"] = browser.get(ESTIMATE)
        roles_before = len(gateway.roles)
        gateway.winner = EnsembleAdapter.RECRUITER
        seen["rerun"] = browser.post(ENSEMBLE, json={"force": True})
        seen["roles"] = gateway.roles[roles_before:]
        seen["latest"] = browser.get(LATEST).json()["data"]
        seen["after"] = client.get("/api/offers/1/brief").json()["data"]["cv"]
        seen["printed"] = capsys.readouterr().out

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    assert seen["estimate"].status_code == 200, seen["estimate"].text
    estimate = seen["estimate"].json()["data"]
    # Every role runs locally, but the shipped JUDGE row falls back to a hosted JUDGE_CLOUD:
    # the estimate is that fallback's upper bound, never "free".
    assert estimate["projected_micro_eur"] > 0
    assert estimate["breaches_cap"] is False and estimate["local"] is False
    assert estimate["cap_micro_eur"] > 0

    assert seen["rerun"].status_code == 200, seen["rerun"].text
    new = seen["rerun"].json()["data"]
    assert new["run_id"] != seen["first"]["run_id"]  # a fresh run, never a cache hit
    assert new["winner"] == "recruiter" and new["chosen"] is None  # no override carried over
    assert seen["latest"]["run_id"] == new["run_id"]

    assert LlmRole.CV_ADAPTER not in seen["roles"]  # the baseline is never recomputed
    assert LlmRole.SCORER not in seen["roles"]
    assert set(ADAPTER_ROLES.values()) <= set(seen["roles"])
    assert seen["roles"].count(LlmRole.JUDGE) == 1

    assert seen["before"]["cv_document"]["summary"][0] != seen["after"]["cv_document"]["summary"][0]
    assert seen["after"]["source"] == "ensemble"
    assert seen["after"]["cv_document"]["summary"][0].startswith(WINNER_MARKER)  # recruiter's

    [requested] = _audited(seen["printed"], "ensemble.rerun_requested")
    assert requested["actor"] == "bruno"
    assert requested["status"] == "requested"
    assert requested["cost_micro_eur"] == estimate["projected_micro_eur"]
    assert _audited(seen["printed"], "ensemble.adopted")
    assert _audited(seen["printed"], "ensemble.completed")
    assert WINNER_MARKER not in seen["printed"]
