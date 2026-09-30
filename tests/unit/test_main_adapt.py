"""Story 3.1 end to end: one scored Offer, one CV, one adaptation, one ``.docx``, one block.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, with a gateway that
answers by role: the persona's CV for the import, a Score for the Scorer, and an adapted CV
(whose header the model rewrote) for the CV adapter.
"""

import io
import re
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import docx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from propulse import main as entry
from propulse.api.offer_client import OfferClient
from propulse.config.models import call_budget, load_model_config
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.scoring import ScorerOutput
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document, faithful_extractor
from tests.fixtures.answers import ANSWER_MARKER, drafter
from tests.fixtures.boot import CLI_HEADERS, BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE, NoRefusals
from tests.fixtures.cv.persona import faithful_document

EXAMPLE = Path(__file__).resolve().parents[2] / "criteria.example.toml"
HOST_DIR = "C:\\Users\\bruno\\ProPulse"
OFFER_TEXT = "PROPULSE-OFFER-3-1: Nous construisons des plateformes RAG."
WAIT_S = 10.0


class Gateway:
    """Answers by role, and records each role's budget and the adapter's language."""

    def __init__(self) -> None:
        self.budgets: dict[LlmRole, float] = {}
        self.languages: list[str] = []
        self.meter = NoRefusals()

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
        if role is LlmRole.CLAIM_EXTRACTOR:
            return schema.model_validate(faithful_extractor(messages).model_dump())
        if role is LlmRole.ANSWER_DRAFTER:
            return schema.model_validate(drafter()(messages).model_dump())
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


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    green_gate_env(monkeypatch, tmp_path)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", HOST_DIR)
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
        seen["again"] = page_client.post("/api/offers/1/package").json()["data"]
        seen["brief_before"] = client.get("/api/offers/1/brief").json()["data"]["application"]
        app_client = TestClient(
            app, headers={"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
        )
        seen["mark"] = app_client.post(
            "/api/offers/1/application/mark-submitted",
            json={"package_version": seen["brief_before"]["package_version"]},
        )
        seen["brief_after"] = client.get("/api/offers/1/brief").json()["data"]["application"]
        seen["offer_id"] = offer["id"]
        seen["detail"] = client.get("/api/offers/1").json()["data"]

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    lines = [line for line in seen["printed"].splitlines() if not line.startswith("{")]
    assert re.fullmatch(r"job [0-9a-f-]{36} started", lines[0])
    assert lines[1:] == [
        "Adapting CV for Offer #1",
        "Attempt 1 of 3",
        "CV adapted for Offer #1",
        "Drafting answers for Offer #1",
        "Attempt 1 of 3",
        "Answers drafted for Offer #1",
        "Offer #1 adapted: ok",
        "open http://127.0.0.1:8000/offers/1/package",
    ]
    written = data_dir / "offers" / seen["offer_id"] / "v1" / "Alex Example - CV.docx"
    host = f"{HOST_DIR}\\offers\\{seen['offer_id']}\\v1\\Alex Example - CV.docx"
    assert written.is_file()
    texts = [paragraph.text for paragraph in docx.Document(str(written)).paragraphs]
    assert texts[0] == "Alex Example"  # the model's rewritten header was put back
    assert any(ADAPTED_MARKER in text for text in texts)
    assert seen["package"]["host_path"] == host
    block = seen["package"]["block"]
    assert block.startswith(
        "--- First name ---\nAlex\n--- Last name ---\nExample\n--- Email ---\nalex@example.com\n"
    )
    assert f"--- CV ---\n{host}\n--- LinkedIn ---\n\n--- Cover letter / motivation ---\n" in block
    assert block.count(ANSWER_MARKER) == 2
    assert block.endswith(f"--- CV file ---\n{host}")
    assert (seen["package"]["package_version"], seen["package"]["created"]) == (1, True)
    assert (seen["again"]["package_version"], seen["again"]["created"]) == (1, False)
    assert seen["again"]["block"] == block
    assert seen["brief_before"] == {"status": "identified", "submitted": None, "package_version": 1}
    assert seen["mark"].status_code == 200, seen["mark"].text
    marked = seen["mark"].json()["data"]
    assert seen["brief_after"] == {
        "status": "submitted_manually",
        "submitted": {"package_version": 1, "at": marked["at"]},
        "package_version": 1,
    }
    assert seen["page"].status_code == 200 and "Alex Example" in seen["page"].text
    assert seen["exported_on_view"] is False  # opening the page writes nothing
    assert gateway.languages == ["fr"]
    assert gateway.budgets[LlmRole.CV_ADAPTER] == call_budget(
        load_model_config(), LlmRole.CV_ADAPTER
    )
    assert gateway.budgets[LlmRole.CLAIM_EXTRACTOR] == call_budget(
        load_model_config(), LlmRole.CLAIM_EXTRACTOR
    )
    assert gateway.budgets[LlmRole.ANSWER_DRAFTER] == call_budget(
        load_model_config(), LlmRole.ANSWER_DRAFTER
    )
    detail = seen["detail"]
    cv_field = [field for field in detail["field_list"]["fields"] if field["label"] == "CV"]
    assert cv_field[0]["value"] == host  # the field list points at the latest version
    assert [item["field"] for item in detail["answers"]] == [
        "Cover letter / motivation",
        "Why this role",
    ]
    assert all(ANSWER_MARKER in item["text"] for item in detail["answers"])
    out = seen["printed"] + capsys.readouterr().out
    assert ADAPTED_MARKER not in out
    assert ANSWER_MARKER not in out
    assert "alex@example.com" not in out
    assert "PROPULSE-OFFER-3-1" not in out


def _import_cv(client: TestClient) -> None:
    draft = client.post("/api/cv/import").json()["data"]["draft_id"]
    assert client.post(f"/api/cv/import/{draft}/confirm").status_code == 200


def test_a_package_sent_before_a_new_cv_can_still_be_marked(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Epic 3 retro S3: after a new CV, the Brief has no current CV and still marks v1."""
    gateway = Gateway()
    monkeypatch.setattr(entry, "build_gateway", lambda settings, config, **wiring: gateway)
    seen: dict[str, Any] = {}

    def body(app: FastAPI) -> None:
        client = TestClient(app, headers=CLI_HEADERS)
        _import_cv(client)
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        argv = ["offer", "add", "--url", "https://jobs.example.com/1", "--title", "Architecte"]
        assert _cli(app, [*argv, "--company", "Example"], monkeypatch, OFFER_TEXT.encode()) == 0
        _wait_scored(app)
        assert _cli(app, ["offer", "adapt", "1"], monkeypatch) == 0
        page_client = TestClient(app, headers={"X-ProPulse-Client": "page"})
        assert page_client.post("/api/offers/1/package").json()["data"]["package_version"] == 1
        changed = docx.Document(str(DOCX_FIXTURE))  # a changed CV: a new version
        changed.add_paragraph("PROPULSE-CV-CHANGED")
        changed.save(str(data_dir / "inbox" / "cv.docx"))
        _import_cv(client)
        seen["brief_before"] = client.get("/api/offers/1/brief").json()["data"]
        app_client = TestClient(
            app, headers={"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
        )
        seen["mark"] = app_client.post(
            "/api/offers/1/application/mark-submitted", json={"package_version": 1}
        )
        seen["brief_after"] = client.get("/api/offers/1/brief").json()["data"]

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    before = seen["brief_before"]
    assert before["cv"] is None
    assert before["application"] == {
        "status": "identified",
        "submitted": None,
        "package_version": 1,
    }
    assert seen["mark"].status_code == 200, seen["mark"].text
    marked = seen["mark"].json()["data"]
    assert marked["package_version"] == 1
    assert seen["brief_after"]["application"] == {
        "status": "submitted_manually",
        "submitted": {"package_version": 1, "at": marked["at"]},
        "package_version": 1,
    }


def test_one_failing_stop_does_not_skip_the_others(capsys: pytest.CaptureFixture[str]) -> None:
    ran: list[str] = []

    def broken() -> None:
        raise RuntimeError("secret detail")

    for stop in (broken, lambda: ran.append("next")):
        entry._stop_quietly(stop)

    assert ran == ["next"]
    out = capsys.readouterr().out
    assert "app.stop_failed" in out and "RuntimeError" in out and "secret" not in out
