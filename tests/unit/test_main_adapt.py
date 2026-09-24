"""Story 3.1 end to end: one scored Offer, one CV, one adaptation, one ``.docx``, one block.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, with a gateway that
answers by role: the persona's CV for the import, a Score for the Scorer, and an adapted CV
(whose header the model rewrote) for the CV adapter.
"""

import io
import shutil
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import docx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from propulse import main as entry
from propulse.api import app as app_module
from propulse.api.offer_client import OfferClient
from propulse.config.models import call_budget, load_model_config
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.scoring import ScorerOutput
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import DOCX_FIXTURE
from tests.fixtures.cv.persona import faithful_document

VALID_KEY = "0123456789abcdef" * 4
CLI_HEADERS = {"X-ProPulse-Client": "cli"}
EXAMPLE = Path(__file__).resolve().parents[2] / "criteria.example.toml"
HOST_DIR = "C:\\Users\\bruno\\ProPulse"
OFFER_TEXT = "PROPULSE-OFFER-3-1: Nous construisons des plateformes RAG."
WAIT_S = 10.0

type Body = Callable[[FastAPI], None]


class Gateway:
    """Answers by role, and records each role's budget and the adapter's language."""

    def __init__(self) -> None:
        self.budgets: dict[LlmRole, float] = {}
        self.languages: list[str] = []

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        self.budgets[role] = timeout_s
        if role is LlmRole.CV_IMPORTER:
            return schema.model_validate(faithful_document().model_dump())
        if role is LlmRole.CV_ADAPTER:
            content = messages[-1].content
            start = content.index("<target_language>") + len("<target_language>")
            self.languages.append(content[start : content.index("</target_language>")].strip())
            return schema.model_validate(adapted_document(rewrite_header=True).model_dump())
        answer = ScorerOutput(
            score=90,
            rationale="Strong RAG fit.",
            matched=("RAG",),
            missed=(),
            required_languages=("fr",),
            offer_language="fr",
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
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", HOST_DIR)
    monkeypatch.delenv("PROPULSE_CV_SOURCE", raising=False)
    monkeypatch.delenv("PROPULSE_SCORE_THRESHOLD", raising=False)
    monkeypatch.setattr(app_module, "GATE_TTL_SECONDS", 0.0)
    (tmp_path / "inbox").mkdir()
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")
    return tmp_path


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, text: bytes = b"") -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text), encoding="utf-8"))
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(app)))


def _wait_scored(app: FastAPI) -> dict[str, Any]:
    client = TestClient(app)
    deadline = time.monotonic() + WAIT_S
    while True:
        offer: dict[str, Any] = client.get("/api/offers/1").json()["data"]
        if "score" in offer or time.monotonic() > deadline:
            return offer
        time.sleep(0.02)


def test_one_offer_one_cv_one_pasteable_block(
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
        argv = ["offer", "add", "--url", "https://jobs.example.com/1", "--title", "Architecte"]
        assert _cli(app, [*argv, "--company", "Example"], monkeypatch, OFFER_TEXT.encode()) == 0
        offer = _wait_scored(app)
        assert offer["target_language"] == "fr"
        capsys.readouterr()

        assert _cli(app, ["offer", "adapt", "1"], monkeypatch) == 0
        seen["printed"] = capsys.readouterr().out
        seen["page"] = client.get("/offers/1/package")
        seen["exported_on_view"] = (data_dir / "offers").exists()
        page_client = TestClient(app, headers={"X-ProPulse-Client": "page"})
        seen["package"] = page_client.post("/api/offers/1/package").json()["data"]
        seen["offer_id"] = offer["id"]

    assert entry.main(Serve(body), probe=Probe()) == entry.EXIT_OK

    lines = [line for line in seen["printed"].splitlines() if not line.startswith("{")]
    assert lines == ["Offer #1 adapted: ok", "open http://127.0.0.1:8000/offers/1/package"]
    written = data_dir / "offers" / seen["offer_id"] / "cv.docx"
    host = f"{HOST_DIR}\\offers\\{seen['offer_id']}\\cv.docx"
    assert written.is_file()
    texts = [paragraph.text for paragraph in docx.Document(str(written)).paragraphs]
    assert texts[0] == "Alex Example"  # the model's rewritten header was put back
    assert any(ADAPTED_MARKER in text for text in texts)
    assert seen["package"]["host_path"] == host
    assert seen["package"]["block"] == (
        "--- Name ---\nAlex Example\n--- Email ---\nalex@example.com\n"
        f"--- LinkedIn URL ---\n\n--- Adapted CV filepath ---\n{host}"
    )
    assert seen["page"].status_code == 200 and "Alex Example" in seen["page"].text
    assert seen["exported_on_view"] is False  # opening the page writes nothing
    assert gateway.languages == ["fr"]
    assert gateway.budgets[LlmRole.CV_ADAPTER] == call_budget(
        load_model_config(), LlmRole.CV_ADAPTER
    )
    out = seen["printed"] + capsys.readouterr().out
    assert ADAPTED_MARKER not in out
    assert "alex@example.com" not in out
    assert "PROPULSE-OFFER-3-1" not in out
