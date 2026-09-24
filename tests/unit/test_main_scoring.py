"""Story 2.4 end to end: criteria, the background Scorer, the default queue, the CLI.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, with a gateway that
answers by schema: the persona's CV for the import, and a Score that reads the Offer's text.
"""

import io
import json
import shutil
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from propulse import main as entry
from propulse.api import app as app_module
from propulse.api.offer_client import OfferClient
from propulse.config.models import call_budget, load_model_config
from propulse.domain.cv import CvDocument
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.scoring import ScorerOutput
from propulse.ports.errors import LlmUnavailable
from scripts.bench_models import OFFERS as BENCH_OFFERS
from tests.fixtures.cv.fakes import DOCX_FIXTURE
from tests.fixtures.cv.persona import faithful_document

VALID_KEY = "0123456789abcdef" * 4
CLI_HEADERS = {"X-ProPulse-Client": "cli"}
EXAMPLE = Path(__file__).resolve().parents[2] / "criteria.example.toml"
FRENCH = next(item.text for item in BENCH_OFFERS if item.key == "strong_fr")
GERMAN = next(item.text for item in BENCH_OFFERS if item.key == "german_required")
ENGLISH = next(item.text for item in BENCH_OFFERS if item.key == "medium")
RATIONALE = "PROPULSE-RATIONALE: strong RAG and architecture fit."
WAIT_S = 10.0

type Body = Callable[[FastAPI], None]


class Gateway:
    """Answers the CV import with the persona, and scores by reading the Offer's text."""

    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.scored: list[str] = []
        self.timeouts: list[float] = []
        self.score = 88
        self.lock = threading.Lock()

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        if schema is CvDocument:
            return schema.model_validate(faithful_document().model_dump())
        if self.down:
            raise LlmUnavailable("no server answered for SCORER")
        offer = json.loads(messages[-1].content)["offer"]
        with self.lock:
            self.scored.append(offer["title"])
            self.timeouts.append(timeout_s)
        german = "Deutsch" in (offer["description"] or "")
        french = "Architecte" in offer["title"]
        answer = ScorerOutput(
            score=60 if german else self.score,
            rationale=RATIONALE,
            matched=("RAG",),
            missed=(),
            required_languages=("de",) if german else ("en",),
            offer_language="de" if german else "fr" if french else "en",
        )
        return schema.model_validate(answer.model_dump())

    def close(self) -> None:
        return None


class Probe:
    def __call__(self, url: str, paths: Sequence[str]) -> bool:
        return True


class Serve:
    def __init__(self, body: Body) -> None:
        self.body = body

    def __call__(self, app: FastAPI) -> None:
        with TestClient(app, headers=CLI_HEADERS):
            self.body(app)


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    monkeypatch.delenv("PROPULSE_SCORE_THRESHOLD", raising=False)
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)
    (tmp_path / "inbox").mkdir()
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")
    return tmp_path


def _serve(monkeypatch: pytest.MonkeyPatch, gateway: Gateway, body: Body) -> None:
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: gateway)
    assert entry.main(Serve(body), probe=Probe()) == entry.EXIT_OK


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, text: bytes = b"") -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text), encoding="utf-8"))
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(app)))


def _printed(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if not line.startswith("{")]


def _import_cv(app: FastAPI) -> None:
    client = TestClient(app, headers=CLI_HEADERS)
    draft = client.post("/api/cv/import").json()["data"]["draft_id"]
    assert client.post(f"/api/cv/import/{draft}/confirm").status_code == 200


def _add(app: FastAPI, monkeypatch: pytest.MonkeyPatch, title: str, text: str, n: int) -> None:
    argv = ["offer", "add", "--url", f"https://jobs.example.com/{n}", "--title", title]
    assert _cli(app, [*argv, "--company", "Example"], monkeypatch, text.encode()) == 0


def _scored(app: FastAPI, count: int) -> list[dict[str, Any]]:
    """Wait for the background Scorer to have scored ``count`` Offers."""
    client = TestClient(app)
    deadline = time.monotonic() + WAIT_S
    while True:
        offers: list[dict[str, Any]] = client.get("/api/offers?all=true").json()["data"]
        if sum("score" in offer for offer in offers) >= count or time.monotonic() > deadline:
            return offers
        time.sleep(0.02)


def test_criteria_then_offers_are_scored_in_the_background(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway()

    def body(app: FastAPI) -> None:
        _import_cv(app)
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        assert _cli(app, ["criteria", "show"], monkeypatch) == 0
        _add(app, monkeypatch, "Architecte Solutions IA", FRENCH, 1)
        _add(app, monkeypatch, "Senior Solution Architect GenAI", GERMAN, 2)
        offers = {offer["display_no"]: offer for offer in _scored(app, 2)}

        assert (offers[1]["score"], offers[1]["score_band"]) == (88, "high")
        assert offers[1]["target_language"] == "fr"
        assert (offers[2]["score"], offers[2]["score_band"]) == (60, "low")
        assert offers[2]["rationale"].startswith("Requires German.")
        assert offers[2]["is_aging"] is False
        capsys.readouterr()

        assert _cli(app, ["offer", "list"], monkeypatch) == 0
        listed = _printed(capsys)
        assert _cli(app, ["offer", "list", "--all"], monkeypatch) == 0
        everything = _printed(capsys)
        assert _cli(app, ["offer", "score", "2"], monkeypatch) == 0
        rescored = _printed(capsys)

        assert listed == [
            "#1 Architecte Solutions IA | Example | - | 88 high",
            "1 offer",
            "1 hidden (below the threshold or in a language you do not work in): offer list --all",
        ]
        assert everything == [
            "#1 Architecte Solutions IA | Example | - | 88 high",
            "#2 Senior Solution Architect GenAI | Example | - | 60 low",
            "2 offers",
        ]
        assert rescored == ["Offer #2 scored 60 (low) (stored result)"]

    _serve(monkeypatch, gateway, body)

    assert sorted(gateway.scored) == ["Architecte Solutions IA", "Senior Solution Architect GenAI"]
    budget = call_budget(load_model_config(), LlmRole.SCORER)
    assert gateway.timeouts == [budget, budget]  # the SCORER chain's budget reaches the gateway
    out = capsys.readouterr().out
    assert RATIONALE not in out
    assert "Deutsch" not in out


def test_a_threshold_drops_low_offers_from_the_default_list(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_SCORE_THRESHOLD", "90")

    def body(app: FastAPI) -> None:
        _import_cv(app)
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        _add(app, monkeypatch, "Data Platform Engineer", ENGLISH, 1)
        _scored(app, 1)
        capsys.readouterr()

        assert _cli(app, ["offer", "list"], monkeypatch) == 0
        assert _printed(capsys) == [
            "0 offers",
            "1 hidden (below the threshold or in a language you do not work in): offer list --all",
        ]
        assert _cli(app, ["offer", "list", "--all"], monkeypatch) == 0
        assert _printed(capsys)[-1] == "1 offer"

    _serve(monkeypatch, Gateway(), body)


def test_unscored_offers_are_scored_at_the_next_start(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def first(app: FastAPI) -> None:
        _import_cv(app)
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        _add(app, monkeypatch, "Architecte Solutions IA", FRENCH, 1)
        client = TestClient(app, headers=CLI_HEADERS)
        refused = client.post("/api/offers/1/score")
        assert refused.status_code == 503
        assert refused.json()["error"]["code"] == "scoring_failed"

    def second(app: FastAPI) -> None:
        assert _scored(app, 1)[0]["score"] == 88

    _serve(monkeypatch, Gateway(down=True), first)
    _serve(monkeypatch, Gateway(), second)


def test_without_criteria_scoring_is_refused_and_named(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def body(app: FastAPI) -> None:
        _add(app, monkeypatch, "Architecte Solutions IA", FRENCH, 1)
        capsys.readouterr()
        assert _cli(app, ["offer", "score", "1"], monkeypatch) == 1
        assert "companion criteria set" in capsys.readouterr().err
        assert _cli(app, ["criteria", "show"], monkeypatch) == 1
        assert _cli(app, ["criteria", "set"], monkeypatch, b"salary = 1\n") == 2
        assert "invalid_input" in capsys.readouterr().err

    _serve(monkeypatch, Gateway(), body)


def test_an_invalid_threshold_is_refused_at_boot(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_SCORE_THRESHOLD", "101")

    assert entry.main(Serve(lambda app: None), probe=Probe()) == entry.EXIT_SETTINGS_INVALID
    assert capsys.readouterr().err.strip() == entry.SETTINGS_REMEDY


def test_new_criteria_rescore_every_offer(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = Gateway()

    def body(app: FastAPI) -> None:
        _import_cv(app)
        _add(app, monkeypatch, "Data Platform Engineer", ENGLISH, 1)
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        assert _scored(app, 1)[0]["score"] == 88

        gateway.score = 75
        lead = EXAMPLE.read_text(encoding="utf-8").replace('"senior"', '"lead"')
        assert _cli(app, ["criteria", "set"], monkeypatch, lead.encode()) == 0
        deadline = time.monotonic() + WAIT_S
        while _scored(app, 1)[0]["score"] != 75 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert _scored(app, 1)[0]["score"] == 75

    _serve(monkeypatch, gateway, body)

    assert gateway.scored == ["Data Platform Engineer", "Data Platform Engineer"]
