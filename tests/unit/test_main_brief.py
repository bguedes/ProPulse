"""Story 3.9A end to end: the Brief's markers are the rows the real gateway writes.

The app is booted by ``main`` on a real keyed store in ``tmp_path``, wired by
``wire_services``. The gateway is the real one, metering into the real cost ledger; only its
provider clients are fakes that answer by schema and report usage, as a real server does. After
a real scoring and generation, the Brief's Score, CV and answers markers name the provider and
model of each role's ``models.toml`` row.
"""

import io
import shutil
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from propulse import main as entry
from propulse.adapters.llm import Gateway as RealGateway
from propulse.api.offer_client import OfferClient
from propulse.composition import local_endpoints
from propulse.config.models import ModelConfig, ModelRow, load_model_config
from propulse.config.pricing import Pricing
from propulse.config.providers import Endpoint
from propulse.domain.answers import DraftOutput
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.domain.scoring import ScorerOutput
from propulse.ports.cost import CostLedger
from tests.fixtures.boot import CLI_HEADERS, BodyServe, Probe, green_gate_env
from tests.fixtures.cv.fakes import DOCX_FIXTURE
from tests.unit.test_main_adapt import EXAMPLE, OFFER_TEXT, Gateway

WAIT_S = 10.0
USAGE = TokenUsage(input_tokens=120, output_tokens=40)


class LocalServer:
    """A provider client answering by schema, reporting usage before each reply."""

    enabled = True

    def __init__(self) -> None:
        self.requests_sent = 0
        self.answers = Gateway()

    def count_tokens(
        self, row: ModelRow, messages: Sequence[ChatMessage], schema: type[BaseModel], t: float
    ) -> int:
        return 0

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        self.requests_sent += 1
        on_usage(USAGE)
        reply = self.answers.complete(_role(schema, messages), messages, schema, timeout_s)
        return reply.model_dump_json()


def _role(schema: type[BaseModel], messages: Sequence[ChatMessage]) -> LlmRole:
    if schema is ScorerOutput:
        return LlmRole.SCORER
    if schema is ClaimExtraction:
        return LlmRole.CLAIM_EXTRACTOR
    if schema is DraftOutput:
        return LlmRole.ANSWER_DRAFTER
    adapting = "<target_language>" in messages[-1].content
    return LlmRole.CV_ADAPTER if adapting else LlmRole.CV_IMPORTER


def _real_gateway(
    settings: object,
    config: ModelConfig,
    *,
    ledger: CostLedger,
    pricing: Pricing,
    on_call: object = None,
) -> RealGateway:
    server = LocalServer()
    clients = {
        provider: server for provider in Provider if provider is not Provider.OPENAI_COMPATIBLE
    }
    return RealGateway(config, clients, pricing=pricing, ledger=ledger)  # type: ignore[arg-type]


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    green_gate_env(monkeypatch, tmp_path)
    monkeypatch.delenv("PROPULSE_SCORE_THRESHOLD", raising=False)
    shutil.copy(DOCX_FIXTURE, tmp_path / "inbox" / "cv.docx")
    return tmp_path


def _cli(app: FastAPI, argv: list[str], monkeypatch: pytest.MonkeyPatch, text: bytes = b"") -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(text), encoding="utf-8"))
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(app)))


def _wait_scored(client: TestClient) -> None:
    deadline = time.monotonic() + WAIT_S
    while "score" not in client.get("/api/offers/1").json()["data"]:
        assert time.monotonic() < deadline, "the Offer was never scored"
        time.sleep(0.02)


def _expected(role: LlmRole) -> dict[str, str]:
    row = load_model_config().for_role(role)
    assert row is not None and row.provider.is_local
    return {"provider": row.provider.value, "model": row.model, "locality": "local"}


def test_the_brief_marks_each_part_with_the_row_the_gateway_wrote(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(entry, "build_gateway", _real_gateway)
    seen: dict[str, Any] = {}

    def body(app: FastAPI) -> None:
        client = TestClient(app, headers=CLI_HEADERS)
        draft = client.post("/api/cv/import").json()["data"]["draft_id"]
        assert client.post(f"/api/cv/import/{draft}/confirm").status_code == 200
        assert _cli(app, ["criteria", "set"], monkeypatch, EXAMPLE.read_bytes()) == 0
        argv = ["offer", "add", "--url", "https://jobs.example.com/1", "--title", "Architecte"]
        assert _cli(app, [*argv, "--company", "Example"], monkeypatch, OFFER_TEXT.encode()) == 0
        _wait_scored(client)
        assert _cli(app, ["offer", "adapt", "1"], monkeypatch) == 0
        seen["brief"] = client.get("/api/offers/1/brief").json()["data"]

    assert entry.main(BodyServe(body), probe=Probe()) == entry.EXIT_OK

    brief = seen["brief"]
    assert brief["score"]["marker"] == _expected(LlmRole.SCORER)
    assert brief["cv"]["marker"] == _expected(LlmRole.CV_ADAPTER)
    assert brief["answers"]["marker"] == _expected(LlmRole.ANSWER_DRAFTER)
    assert brief["complete"] is True


def _endpoint(name: str, base_url: str) -> Endpoint:
    return Endpoint(
        name=name,
        base_url=base_url,
        structured_mode="json_object",
        reasoning_style="none",
        data_policy="stays on the machine",
    )


def test_the_local_endpoints_are_those_whose_host_is_this_machine() -> None:
    endpoints = [
        _endpoint("vllm", "https://localhost:8443/v1"),
        _endpoint("loop", "https://127.0.0.1/v1"),
        _endpoint("six", "https://[::1]:9000/v1"),
        _endpoint("docker", "https://host.docker.internal/v1"),
        _endpoint("openrouter", "https://openrouter.ai/api/v1"),
    ]
    routing = ModelConfig(rows={}, endpoints={item.name: item for item in endpoints})

    assert local_endpoints(routing) == frozenset({"vllm", "loop", "six", "docker"})
