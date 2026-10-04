"""Story 4.3b acceptance: the Ensemble joins generation, through the composed app.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, ``PROPULSE_ENSEMBLE`` set or
not, with a gateway that answers by role. ``offer adapt 1`` runs a generation job; then the
package page and the Brief are read. With the Ensemble on and a Judge that picks ``recruiter``,
the package's CV is the recruiter's; with every candidate inventing a claim, the baseline stays
and the Brief names why, and Copy Package still works; with the Ensemble off, nothing changes.
"""

import io
import shutil
import threading
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import docx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sqlalchemy import select

from propulse import main as entry
from propulse.adapters.store import CostLedgerRow, StoreCostLedger
from propulse.api.offer_client import OfferClient
from propulse.domain.cost import CostEntry, month_of
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import ADAPTER_ROLES
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.scoring import ScorerOutput
from propulse.ports.cost import CostLedger
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.answers import drafter
from tests.fixtures.boot import CLI_HEADERS, BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE, NoRefusals
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.ensemble import decision_for, invented_document, judged_adapters, unsupported

EXAMPLE = Path(__file__).resolve().parents[2] / "criteria.example.toml"
OFFER_TEXT = "PROPULSE-OFFER-4-3B: We build RAG platforms for the Paris office."
WINNER_MARKER = "PROPULSE-RECRUITER-WINNER"
WAIT_S = 10.0
PAGE_HEADERS = {"X-ProPulse-Client": "page"}


def recruiter_document() -> CvDocument:
    """The recruiter's candidate: faithful, with a summary only it writes."""
    return adapted_document().model_copy(
        update={"summary": (f"{WINNER_MARKER} Architect of retrieval platforms.",)}
    )


class Gateway:
    """Answers every role; ``documents`` replaces an Ensemble adapter's answer."""

    def __init__(self, documents: dict[LlmRole, CvDocument]) -> None:
        self.documents = documents
        self.roles: list[LlmRole] = []
        self.calls: list[tuple[LlmRole, str | None]] = []
        self.meter = NoRefusals()
        self.ledger: CostLedger | None = None
        self._lock = threading.Lock()

    def _meter(self, role: LlmRole, run_key: str | None) -> None:
        """A real call's ledger row, its model named after its role, as the gateway writes."""
        if self.ledger is None:
            return
        now = datetime.now(UTC)
        self.ledger.record(
            CostEntry(
                occurred_at=now,
                month=month_of(now),
                role=role.value,
                provider="ollama",
                model=f"{role.value.lower()}-model",
                run_key=run_key,
            )
        )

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
            self.roles.append(role)
            self.calls.append((role, run_key))
            self._meter(role, run_key)
        if role is LlmRole.CV_IMPORTER:
            return schema.model_validate(faithful_document().model_dump())
        if role is LlmRole.CV_ADAPTER:
            return schema.model_validate(adapted_document().model_dump())
        if role in ADAPTER_ROLES.values():
            document = self.documents.get(role, adapted_document())
            return schema.model_validate(document.model_dump())
        if role is LlmRole.CLAIM_EXTRACTOR:
            return schema.model_validate(unsupported(messages).model_dump())
        if role is LlmRole.JUDGE:
            decision = decision_for(judged_adapters(messages))
            return schema.model_validate(decision.model_dump(mode="json"))
        if role is LlmRole.ANSWER_DRAFTER:
            return schema.model_validate(drafter()(messages).model_dump())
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
    monkeypatch.delenv("PROPULSE_ENSEMBLE", raising=False)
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


def _generate(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> dict[str, Any]:
    """Boot the app on ``gateway``, score Offer #1, generate it, then read its package and Brief."""

    def build(settings: object, config: object, **wiring: Any) -> Gateway:  # noqa: ANN401
        gateway.ledger = wiring["ledger"]
        return gateway

    monkeypatch.setattr(entry, "build_gateway", build)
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
        seen["code"] = _cli(app, ["offer", "adapt", "1"], monkeypatch)
        seen["printed"] = capsys.readouterr().out
        seen["brief"] = client.get("/api/offers/1/brief").json()["data"]
        seen["package"] = TestClient(app, headers=PAGE_HEADERS).post("/api/offers/1/package")
        seen["offer_id"] = client.get("/api/offers/1").json()["data"]["id"]
        seen["links"] = _links(gateway)
        capsys.readouterr()

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK
    return seen


def _exported(data_dir: Path, seen: dict[str, Any]) -> str:
    """The text of the CV ``.docx`` Copy Package exported, version 1."""
    written = data_dir / "offers" / seen["offer_id"] / "v1" / "Alex Example - CV.docx"
    return "\n".join(paragraph.text for paragraph in docx.Document(str(written)).paragraphs)


def _links(gateway: Gateway) -> list[tuple[str, str | None, str | None]]:
    """Every zero-cost ledger row pointing at another run: role, run key, run reused."""
    ledger = gateway.ledger
    assert isinstance(ledger, StoreCostLedger)
    with ledger._sessions.unit_of_work() as uow:  # noqa: SLF001 - the test reads the rows
        rows = uow.session.scalars(
            select(CostLedgerRow).where(CostLedgerRow.cache_hit_of.is_not(None))
        ).all()
        return [(row.role, row.run_key, row.cache_hit_of) for row in rows]


def _lines(printed: str) -> list[str]:
    return [line for line in printed.splitlines() if not line.startswith("{")]


def test_with_the_ensemble_on_the_judges_recruiter_is_the_package_cv(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_ENSEMBLE", "1")
    gateway = Gateway({LlmRole.ENSEMBLE_RECRUITER: recruiter_document()})

    seen = _generate(gateway, monkeypatch, capsys)

    assert seen["code"] == 0
    lines = _lines(seen["printed"])
    assert "Ensemble: three adapters writing" in lines
    assert "Ensemble: winner recruiter (ok)" in lines
    assert lines.index("Ensemble: winner recruiter (ok)") < lines.index("CV adapted for Offer #1")
    assert "Offer #1 adapted: ok" in lines
    assert seen["package"].status_code == 200, seen["package"].text
    assert WINNER_MARKER in _exported(data_dir, seen)  # the package's CV is the recruiter's
    [recruiter_key] = {key for role, key in gateway.calls if role is LlmRole.ENSEMBLE_RECRUITER}
    [link] = [row for row in seen["links"] if row[0] == "ENSEMBLE_RECRUITER"]
    assert link[2] == recruiter_key  # the adopted run key points at the recruiter's call
    assert seen["brief"]["cv"]["marker"] == {
        "provider": "ollama",
        "model": "ensemble_recruiter-model",
        "locality": "local",
    }
    cv = seen["brief"]["cv"]
    assert cv["source"] == "ensemble" and cv["ensemble_fallback"] is None
    assert cv["cv_document"]["summary"][0].startswith(WINNER_MARKER)
    assert LlmRole.CV_ADAPTER in gateway.roles and LlmRole.JUDGE in gateway.roles
    assert gateway.roles.index(LlmRole.CV_ADAPTER) < gateway.roles.index(LlmRole.JUDGE)
    assert WINNER_MARKER not in seen["printed"] and ADAPTED_MARKER not in seen["printed"]


def test_with_no_survivor_the_baseline_stays_and_the_brief_says_why(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_ENSEMBLE", "1")
    every = {role: invented_document() for role in ADAPTER_ROLES.values()}
    gateway = Gateway(every)

    seen = _generate(gateway, monkeypatch, capsys)

    assert seen["code"] == 0
    lines = _lines(seen["printed"])
    assert "Offer #1 adapted: ok" in lines  # the Ensemble never fails the job
    assert any(
        line.startswith("Ensemble: kept the baseline: no candidate survived") for line in lines
    )
    cv = seen["brief"]["cv"]
    assert cv["source"] == "baseline"
    assert cv["ensemble_fallback"].startswith("no candidate survived: ats discarded by claims")
    assert cv["cv_document"]["summary"][0].startswith(ADAPTED_MARKER)
    assert seen["package"].status_code == 200, seen["package"].text  # Copy Package still works
    assert ADAPTED_MARKER in _exported(data_dir, seen)
    assert LlmRole.JUDGE not in gateway.roles


def test_with_the_ensemble_off_generation_is_unchanged(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = Gateway({LlmRole.ENSEMBLE_RECRUITER: recruiter_document()})

    seen = _generate(gateway, monkeypatch, capsys)

    assert seen["code"] == 0
    lines = _lines(seen["printed"])
    assert not any(line.startswith("Ensemble:") for line in lines)
    assert not set(gateway.roles) & {*ADAPTER_ROLES.values(), LlmRole.JUDGE}
    cv = seen["brief"]["cv"]
    assert (cv["source"], cv["ensemble_fallback"]) == ("baseline", None)
    assert seen["package"].status_code == 200, seen["package"].text
    assert WINNER_MARKER not in _exported(data_dir, seen)
    assert ADAPTED_MARKER in _exported(data_dir, seen)
