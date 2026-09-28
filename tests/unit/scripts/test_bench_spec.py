"""The model bench: spec parsing, the hosted routing, and the first-attempt verdict with EUR."""

import importlib.util
import json
import sys
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType, ModuleType

import pytest
from pydantic import BaseModel

from propulse.adapters.llm import Gateway
from propulse.config.models import ModelConfig, ModelConfigError, ModelRow, load_model_config
from propulse.config.pricing import Pricing
from propulse.config.providers import Endpoint
from propulse.domain.cost import ModelRates, TokenUsage
from propulse.domain.llm import ChatMessage, LlmRole, Provider

BENCH_PATH = Path(__file__).resolve().parents[3] / "scripts" / "bench_models.py"
MESSAGES = (ChatMessage(role="user", content="Write it."),)
VALID = json.dumps({"subject": "s", "greeting": "g", "paragraphs": ["p"], "closing": "c"})
USAGE = TokenUsage(input_tokens=1000, output_tokens=100)
RATES = ModelRates(
    input_per_mtok=Decimal(2),
    output_per_mtok=Decimal(10),
    cache_read_per_mtok=Decimal(2),
    cache_write_per_mtok=Decimal(2),
)
COST_PER_REQUEST_EUR = 0.003  # 1000 × 2 + 100 × 10 micro-USD, at 1 EUR per USD


def _load_bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_models", BENCH_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


bench = _load_bench()


def _endpoint(style: str = "reasoning_effort") -> Endpoint:
    return Endpoint.model_validate(
        {
            "name": "acme",
            "base_url": "https://api.acme.test/v1",
            "structured_mode": "json_object",
            "reasoning_style": style,
            "data_policy": "test only",
        }
    )


def _declared(style: str = "reasoning_effort") -> dict[str, Endpoint]:
    return {"acme": _endpoint(style)}


def _shipped(style: str = "reasoning_effort") -> ModelConfig:
    return ModelConfig(rows=load_model_config().rows, endpoints=MappingProxyType(_declared(style)))


# --------------------------------------------------------------------------- parse_spec


def test_a_declared_prefix_makes_a_hosted_spec_keeping_the_rest_of_the_model() -> None:
    spec = bench.parse_spec("acme:vendor/model:free@low", _declared())

    assert spec.hosted
    assert (spec.model, spec.effort, spec.endpoint.name) == ("vendor/model:free", "low", "acme")


def test_a_spec_without_a_prefix_is_an_lm_studio_model() -> None:
    spec = bench.parse_spec("qwen/qwen3.6-35b-a3b@none", _declared())

    assert not spec.hosted
    assert (spec.model, spec.effort) == ("qwen/qwen3.6-35b-a3b", "none")
    assert bench.parse_spec("openai/gpt-oss-20b", {}).effort is None


def test_an_unknown_effort_is_refused() -> None:
    with pytest.raises(SystemExit, match="effort"):
        bench.parse_spec("acme:gpt-x@max", _declared())


def test_an_undeclared_prefix_is_refused_naming_it() -> None:
    with pytest.raises(SystemExit) as caught:
        bench.parse_spec("nowhere:gpt-x", _declared())

    assert "nowhere" in str(caught.value) and "providers.toml" in str(caught.value)


@pytest.mark.parametrize("spec", ["acme:", "acme:@low", "@none", "", "acme: @low"])
def test_a_spec_without_a_model_is_refused(spec: str) -> None:
    with pytest.raises(SystemExit, match="name a model"):
        bench.parse_spec(spec, _declared())


def test_an_invalid_shipped_routing_is_refused_naming_the_spec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> ModelConfig:
        raise ModelConfigError("models.toml: could not be read")

    monkeypatch.setattr(bench, "load_model_config", broken)
    spec = bench.parse_spec("m/x", {})

    with pytest.raises(SystemExit) as caught:
        bench._gateway(spec, bench._Ledger())

    assert str(caught.value) == "m/x: models.toml: could not be read"


def test_the_data_policy_is_named_before_a_hosted_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    said: list[str] = []
    order: list[str] = []
    spec = bench.parse_spec("acme:gpt-x", _declared())
    monkeypatch.setattr(bench, "_say", lambda message: said.append(message))
    monkeypatch.setattr(bench, "_gateway", lambda spec, ledger: _Closing())

    def tasks(*args: object) -> list[object]:
        order.append(f"tasks after {len(said)} line(s)")
        return []

    monkeypatch.setattr(bench, "_run_tasks", tasks)

    bench.bench_model(spec, ["scoring"], tmp_path / "cv.docx", tmp_path, skip_load=True)

    assert said == ["  [acme:gpt-x] sends your CV to api.acme.test: test only"]
    assert order == ["tasks after 1 line(s)"]


class _Closing:
    def close(self) -> None:
        return None


# --------------------------------------------------------------------------- _routing


def test_a_hosted_spec_routes_every_role_to_its_endpoint_without_fallback() -> None:
    spec = bench.parse_spec("acme:gpt-x@high", _declared())

    routing = bench._routing(spec, _shipped())

    assert set(routing.rows) == {role.value for role in LlmRole}
    for row in routing.rows.values():
        assert (row.provider, row.endpoint, row.model) == (
            Provider.OPENAI_COMPATIBLE,
            "acme",
            "gpt-x",
        )
        assert (row.effort, row.fallback) == ("high", None)


def test_a_local_spec_only_repoints_the_lm_studio_rows() -> None:
    routing = bench._routing(bench.parse_spec("m/x@none", {}), _shipped())

    assert routing.for_role(LlmRole.SCORER).model == "m/x"
    assert routing.for_role(LlmRole.SCORER).effort == "none"
    assert routing.rows["JUDGE_CLOUD"].provider is Provider.ANTHROPIC


def test_an_effort_the_endpoint_cannot_express_is_refused() -> None:
    spec = bench.parse_spec("acme:gpt-x@low", _declared("thinking"))

    with pytest.raises(SystemExit, match="thinking"):
        bench._routing(spec, _shipped("thinking"))


# --------------------------------------------------------------------------- the verdict


class Scripted:
    """A hosted provider that plays back replies, each reporting ``USAGE``."""

    enabled = True
    host = "api.acme.test"

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.requests_sent = 0

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        return 100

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
        return self.replies.pop(0)


def _bench_gateway(*replies: str) -> tuple[object, object]:
    spec = bench.parse_spec("acme:gpt-x", _declared())
    routing = bench._routing(spec, _shipped())
    ledger = bench._Ledger()
    provider = bench._Counted(Scripted(*replies))
    pricing = Pricing(
        eur_per_usd=Decimal(1),
        cap_micro_eur=10_000_000,
        models=MappingProxyType({"acme:gpt-x": RATES}),
    )
    gateway = Gateway(routing, {}, endpoints={"acme": provider}, pricing=pricing, ledger=ledger)
    return bench.BenchGateway(gateway, provider), ledger


def _letter(gateway: object) -> Callable[[], dict[str, object]]:
    def body() -> dict[str, object]:
        gateway.complete(LlmRole.CV_ADAPTER, MESSAGES, bench.CoverLetter, 30)  # type: ignore[attr-defined]
        return {}

    return body


def test_a_task_answered_at_once_passes_at_the_first_attempt_and_is_priced() -> None:
    gateway, ledger = _bench_gateway(VALID)

    result = bench._timed("letter_en", gateway, ledger, _letter(gateway))

    assert result.ok and result.first_attempt
    assert (result.input_tokens, result.output_tokens) == (1000, 100)
    assert result.eur == pytest.approx(COST_PER_REQUEST_EUR)


def test_one_retry_fails_the_first_attempt_but_the_task_still_passes() -> None:
    gateway, ledger = _bench_gateway('{"subject": 1}', VALID)

    result = bench._timed("letter_en", gateway, ledger, _letter(gateway))

    assert result.ok and not result.first_attempt
    assert result.eur == pytest.approx(2 * COST_PER_REQUEST_EUR)  # both requests are billed


def test_a_re_ask_fails_the_first_attempt() -> None:
    gateway, ledger = _bench_gateway(VALID, VALID)

    def twice() -> dict[str, object]:
        _letter(gateway)()
        _letter(gateway)()
        return {}

    result = bench._timed("letter_en", gateway, ledger, twice)

    assert result.ok and not result.first_attempt
