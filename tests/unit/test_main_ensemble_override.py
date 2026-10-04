"""Story 4.5 acceptance: the user overrules the Judge, through the composed app.

The app is booted by ``main`` on a real keyed store in ``tmp_path`` with ``PROPULSE_ENSEMBLE``
set and a Judge that picks ``ats``. ``offer adapt 1`` runs a generation job, which adopts the
Judge's ats. Then the user chooses recruiter in the overlay's run: the override is stored, audited
``judge.overridden`` (ats to recruiter), the Brief says the CV is his choice, and the package
frozen afterwards carries recruiter's CV. Choosing ats again returns to the Judge's pick.
"""

import io
import json
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import docx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from propulse import main as entry
from propulse.api.offer_client import OfferClient
from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.llm import ChatMessage, LlmRole
from tests.fixtures.adaptation import ADAPTED_MARKER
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
PAGE_HEADERS = {"X-ProPulse-Client": "page"}
OVERRIDE = "/api/offers/1/ensemble/override"


class AtsJudge(Gateway):
    """The 4.3b gateway, whose Judge picks ``ats``."""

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
            decision = decision_for(judged_adapters(messages), winner=EnsembleAdapter.ATS)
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
    """The audit lines of ``event`` printed on stdout."""
    found = [json.loads(line) for line in printed.splitlines() if line.startswith("{")]
    return [line for line in found if line.get("event") == event]


def _exported(data_dir: Path, offer_id: str) -> str:
    written = data_dir / "offers" / offer_id / "v1" / "Alex Example - CV.docx"
    return "\n".join(paragraph.text for paragraph in docx.Document(str(written)).paragraphs)


def test_the_user_overrules_the_judge_and_the_frozen_package_carries_his_choice(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = AtsJudge({LlmRole.ENSEMBLE_RECRUITER: recruiter_document()})

    def build(settings: object, config: object, **wiring: Any) -> AtsJudge:  # noqa: ANN401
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
        capsys.readouterr()
        seen["judged"] = client.get("/api/offers/1/brief").json()["data"]["cv"]
        latest = browser.get("/api/offers/1/ensemble/latest").json()["data"]
        seen["latest"] = latest
        seen["stale"] = browser.post(OVERRIDE, json={"run_id": str(uuid4()), "adapter": "ats"})
        seen["chosen"] = browser.post(
            OVERRIDE, json={"run_id": latest["run_id"], "adapter": "recruiter"}
        )
        seen["reread"] = browser.get("/api/offers/1/ensemble/latest").json()["data"]
        seen["brief"] = client.get("/api/offers/1/brief").json()["data"]["cv"]
        seen["package"] = TestClient(app, headers=PAGE_HEADERS).post("/api/offers/1/package")
        seen["offer_id"] = client.get("/api/offers/1").json()["data"]["id"]
        seen["back"] = browser.post(OVERRIDE, json={"run_id": latest["run_id"], "adapter": "ats"})
        seen["restored"] = client.get("/api/offers/1/brief").json()["data"]["cv"]
        seen["printed"] = capsys.readouterr().out

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    judged = seen["judged"]  # generation adopted the Judge's ats
    assert (judged["source"], judged["overridden"]) == ("ensemble", False)
    assert judged["cv_document"]["summary"][0].startswith(ADAPTED_MARKER)
    latest = seen["latest"]
    assert (latest["judge_winner"], latest["chosen"]) == ("ats", None)

    assert seen["stale"].status_code == 409, seen["stale"].text
    assert seen["stale"].json()["error"]["code"] == "override_stale"

    chosen = seen["chosen"]
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["data"]["chosen"] == "recruiter"
    assert chosen.json()["data"]["judge_winner"] == "ats"  # the Judge's decision stays as judged
    assert (seen["reread"]["chosen"], seen["reread"]["winner"]) == ("recruiter", "ats")
    cv = seen["brief"]
    assert (cv["source"], cv["overridden"]) == ("ensemble", True)
    assert cv["cv_document"]["summary"][0].startswith(WINNER_MARKER)
    assert cv["marker"]["model"] == "ensemble_recruiter-model"
    assert seen["package"].status_code == 200, seen["package"].text
    assert WINNER_MARKER in _exported(data_dir, seen["offer_id"])  # the frozen package's CV

    assert seen["back"].status_code == 200
    assert seen["back"].json()["data"]["chosen"] == "ats"
    restored = seen["restored"]
    assert (restored["source"], restored["overridden"]) == ("ensemble", False)
    assert restored["cv_document"]["summary"][0].startswith(ADAPTED_MARKER)

    entries = _audited(seen["printed"], "judge.overridden")
    assert [(e["payload"]["from"], e["payload"]["to"]) for e in entries] == [
        ("ats", "recruiter"),
        ("ats", "ats"),
    ]
    assert all(e["component"] == "judge" and e["actor"] == "bruno" for e in entries)
    assert entries[0]["payload"]["run_id"] == latest["run_id"]
    assert WINNER_MARKER not in seen["printed"] and ADAPTED_MARKER not in seen["printed"]
    assert LlmRole.JUDGE in gateway.roles
