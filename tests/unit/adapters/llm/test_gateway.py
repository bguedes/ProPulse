"""The gateway: routing, validation, retries, fallback, typed errors, one audit entry a call."""

import dataclasses
import json
from collections.abc import Callable, Iterator

import httpx
import httpx2
import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.adapters.llm import build_gateway
from propulse.adapters.llm.anthropic_provider import AnthropicProvider
from propulse.adapters.llm.conversation import InvalidConversation
from propulse.adapters.llm.gateway import (
    COMPLETED_EVENT,
    FAILED_EVENT,
    SLOW_PATH_THRESHOLD_MS,
    Gateway,
    ProviderClient,
    input_hash,
)
from propulse.adapters.llm.lmstudio_provider import LmStudioProvider
from propulse.adapters.llm.ollama_provider import OllamaProvider
from propulse.config.models import ModelConfig, ModelRow, load_model_config
from propulse.config.pricing import Pricing, load_pricing
from propulse.config.providers import Endpoint
from propulse.config.settings import Settings
from propulse.domain.cost import TokenUsage
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.domain.llm_calls import LlmCallRecord
from propulse.ports.errors import LlmBudgetSpent, LlmRefused, LlmSchemaViolation, LlmUnavailable
from propulse.ports.llm import LLMGateway
from tests.fixtures.cv.fakes import Clock, RecordingSink
from tests.unit.adapters.llm.support import (
    MESSAGES,
    SECRET_OUTPUT,
    SECRET_PROMPT,
    VALID,
    InMemoryLedger,
    Reply,
    ScriptedProvider,
    Verdict,
    local_row,
    routing,
)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _gateway(
    local: ProviderClient,
    cloud: ProviderClient | None = None,
    clock: Callable[[], float] | None = None,
    ledger: InMemoryLedger | None = None,
) -> Gateway:
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: local,
        Provider.ANTHROPIC: cloud or ScriptedProvider(),
    }
    return Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=ledger or InMemoryLedger(),
        clock=clock or Clock(),
    )


def _transient(count: int) -> list[Reply]:
    return [LlmUnavailable("down", transient=True) for _ in range(count)]


def test_the_gateway_satisfies_the_port() -> None:
    gateway: LLMGateway = _gateway(ScriptedProvider())

    assert gateway is not None


def test_local_success_returns_a_typed_instance_and_one_completed_entry(
    sink: RecordingSink,
) -> None:
    clock = Clock()
    local = ScriptedProvider(VALID, clock=clock, step=1.0)

    verdict = _gateway(local, clock=clock).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert verdict == Verdict(score=91, rationale=SECRET_OUTPUT)
    assert local.calls == [("SCORER", 30)]
    [entry] = sink.entries
    assert entry.event == COMPLETED_EVENT
    assert entry.component == "gateway"
    assert entry.provider == "lmstudio"
    assert entry.model == "openai/gpt-oss-20b"
    assert entry.status == "ok"
    assert entry.cost_micro_eur == 0
    assert entry.duration_ms == 1000
    assert entry.input_hash == input_hash(MESSAGES, Verdict)
    assert entry.output_hash == short_hash(verdict.model_dump_json())
    assert dict(entry.payload or {}) == {"role": "SCORER", "attempts": 1, "fallback_used": False}


def test_the_row_timeout_caps_the_callers_budget(sink: RecordingSink) -> None:
    local = ScriptedProvider(VALID)

    _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=10_000)

    assert local.calls == [("SCORER", 180)]


@pytest.mark.parametrize("budget", [0, -1.0, float("nan"), float("inf")])
def test_a_non_positive_or_non_finite_budget_is_refused_before_any_call(
    sink: RecordingSink, budget: float
) -> None:
    local = ScriptedProvider(VALID)

    with pytest.raises(ValueError, match="timeout_s"):
        _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=budget)

    assert local.calls == []
    assert sink.entries == []


def test_the_budget_covers_every_attempt_and_stops_when_spent(sink: RecordingSink) -> None:
    clock = Clock()
    local = ScriptedProvider(*_transient(3), clock=clock, step=50.0)

    with pytest.raises(LlmUnavailable, match="budget") as caught:
        _gateway(local, clock=clock).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=100)

    assert caught.value.transient
    assert isinstance(caught.value, LlmBudgetSpent)
    assert caught.value.budget_s == 100
    assert local.calls == [("SCORER", 100), ("SCORER", 50)]
    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.status == "unavailable"
    assert dict(entry.payload or {})["attempts"] == 2


def test_a_schema_violation_is_retried_and_the_second_reply_wins(sink: RecordingSink) -> None:
    local = ScriptedProvider('{"score": "high"}', VALID)

    verdict = _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert verdict.score == 91
    [entry] = sink.entries
    assert entry.event == COMPLETED_EVENT
    assert dict(entry.payload or {})["attempts"] == 2


def test_prose_is_never_salvaged(sink: RecordingSink) -> None:
    prose = f"Sure! Here is the JSON: {VALID}"
    local = ScriptedProvider(prose, prose, prose)

    with pytest.raises(LlmSchemaViolation) as caught:
        _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert SECRET_OUTPUT not in str(caught.value)
    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.status == "schema_violation"
    assert entry.output_hash is None
    assert dict(entry.payload or {}) == {"role": "SCORER", "attempts": 3, "fallback_used": False}


def test_a_transient_failure_is_retried(sink: RecordingSink) -> None:
    local = ScriptedProvider(*_transient(1), VALID)

    assert _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30).score == 91
    assert len(local.calls) == 2


def test_a_non_transient_failure_skips_the_retries(sink: RecordingSink) -> None:
    local = ScriptedProvider(LlmUnavailable("model not pulled"))

    with pytest.raises(LlmUnavailable, match="model not pulled"):
        _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert len(local.calls) == 1
    [entry] = sink.entries
    assert entry.status == "unavailable"
    assert entry.cost_micro_eur == 0


def test_a_non_transient_local_failure_never_reaches_the_cloud(sink: RecordingSink) -> None:
    local = ScriptedProvider(LlmUnavailable("model not loaded: load it in LM Studio"))
    cloud = ScriptedProvider(VALID)

    with pytest.raises(LlmUnavailable, match="load it in LM Studio"):
        _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert len(local.calls) == 1
    assert cloud.calls == []
    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.cost_micro_eur == 0
    assert dict(entry.payload or {})["fallback_used"] is False


def test_exhausted_local_falls_back_to_the_cloud(sink: RecordingSink) -> None:
    local = ScriptedProvider("{}", "{}", "{}")
    cloud = ScriptedProvider(VALID)

    verdict = _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert verdict.score == 91
    assert [name for name, _ in local.calls] == ["JUDGE"] * 3
    assert cloud.calls == [("JUDGE_CLOUD", 30)]
    [entry] = sink.entries
    assert entry.event == COMPLETED_EVENT
    assert entry.provider == "anthropic"
    assert entry.model == "claude-opus-5"
    assert entry.cost_micro_eur == 0  # the scripted cloud reported no usage
    assert dict(entry.payload or {}) == {"role": "JUDGE", "attempts": 4, "fallback_used": True}


def test_the_fallback_row_honours_its_own_max_retries(sink: RecordingSink) -> None:
    local = ScriptedProvider(*_transient(3))
    cloud = ScriptedProvider(*_transient(1), VALID)

    verdict = _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert verdict.score == 91
    assert len(cloud.calls) == 2
    [entry] = sink.entries
    assert dict(entry.payload or {})["attempts"] == 5


@pytest.mark.parametrize(
    ("fallback_errors", "raised", "status"),
    [
        ([LlmSchemaViolation("x")] * 2, LlmSchemaViolation, "schema_violation"),
        ([LlmUnavailable("rejected")], LlmUnavailable, "unavailable"),
    ],
)
def test_a_failing_fallback_raises_its_own_typed_error(
    sink: RecordingSink, fallback_errors: list[Reply], raised: type[Exception], status: str
) -> None:
    local = ScriptedProvider(*_transient(3))
    cloud = ScriptedProvider(*fallback_errors)

    with pytest.raises(raised):
        _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert len(cloud.calls) == len(fallback_errors)
    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.status == status
    assert entry.cost_micro_eur == 0
    assert dict(entry.payload or {})["fallback_used"] is True


def test_a_disabled_cloud_fallback_is_skipped_and_the_local_error_kept(
    sink: RecordingSink,
) -> None:
    errors = _transient(3)
    local = ScriptedProvider(*errors)
    cloud = ScriptedProvider(VALID, enabled=False)

    with pytest.raises(LlmUnavailable) as caught:
        _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert caught.value is errors[-1]
    assert any("propulse/anthropic-api-key" in note for note in caught.value.__notes__)
    assert cloud.calls == []
    [entry] = sink.entries
    assert entry.cost_micro_eur == 0
    assert entry.provider == "lmstudio"
    assert dict(entry.payload or {})["fallback_used"] is False


def test_a_refusal_is_neither_retried_nor_rerouted(sink: RecordingSink) -> None:
    local = ScriptedProvider(LlmRefused("refused"))
    cloud = ScriptedProvider(VALID)

    with pytest.raises(LlmRefused):
        _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert len(local.calls) == 1
    assert cloud.calls == []
    [entry] = sink.entries
    assert entry.status == "refused"


def test_a_role_without_fallback_raises_after_its_retries(sink: RecordingSink) -> None:
    local = ScriptedProvider(*_transient(3))

    with pytest.raises(LlmUnavailable):
        _gateway(local).complete(LlmRole.CV_IMPORTER, MESSAGES, Verdict, timeout_s=30)

    assert len(local.calls) == 3
    [entry] = sink.entries
    assert dict(entry.payload or {})["fallback_used"] is False


def test_an_unexpected_provider_exception_is_reported_by_type_only(sink: RecordingSink) -> None:
    local = ScriptedProvider(RuntimeError(SECRET_PROMPT))
    cloud = ScriptedProvider(VALID)

    with pytest.raises(LlmUnavailable) as caught:
        _gateway(local, cloud).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert "RuntimeError" in str(caught.value)
    assert SECRET_PROMPT not in str(caught.value)
    assert caught.value.__cause__ is None
    assert cloud.calls == []
    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.status == "unavailable"
    assert dict(entry.payload or {})["error_type"] == "RuntimeError"
    assert SECRET_PROMPT not in entry.model_dump_json()


def test_a_badly_shaped_conversation_is_refused_before_the_count(sink: RecordingSink) -> None:
    sent: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(500)

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    cloud = AnthropicProvider("sk-ant-test", http_client=client)
    local = ScriptedProvider(*_transient(3))
    ending_with_assistant = (*MESSAGES, ChatMessage(role="assistant", content="{"))

    with pytest.raises(InvalidConversation):
        _gateway(local, cloud).complete(LlmRole.JUDGE, ending_with_assistant, Verdict, timeout_s=30)

    assert sent == []
    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.status == "invalid_request"
    assert entry.cost_micro_eur == 0


def test_the_input_hash_depends_on_the_messages_and_the_schema() -> None:
    class Other(BaseModel):
        score: int

    def same_name() -> type[BaseModel]:
        class Verdict(BaseModel):
            score: int
            reason: str

        return Verdict

    other_messages = (ChatMessage(role="user", content="another offer"),)

    assert input_hash(MESSAGES, Verdict) == input_hash(tuple(MESSAGES), Verdict)
    assert input_hash(MESSAGES, Verdict) != input_hash(MESSAGES, Other)
    assert input_hash(MESSAGES, Verdict) != input_hash(MESSAGES, same_name())
    assert input_hash(MESSAGES, Verdict) != input_hash(other_messages, Verdict)


@pytest.mark.parametrize("succeeds", [True, False])
def test_neither_stdout_nor_the_audit_row_holds_prompt_or_output_text(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str], succeeds: bool
) -> None:
    replies: list[Reply] = [VALID] if succeeds else [f'{{"rationale": "{SECRET_OUTPUT}"}}'] * 3
    local = ScriptedProvider(*replies)

    try:
        _gateway(local).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)
    except LlmSchemaViolation:
        assert not succeeds

    out = capsys.readouterr().out
    [line] = out.splitlines()
    [entry] = sink.entries
    row = entry.model_dump_json()
    for text in (SECRET_PROMPT, SECRET_OUTPUT, "You score job offers."):
        assert text not in out
        assert text not in row
    assert json.loads(line)["event"] == entry.event


# --------------------------------------------------------------------------- build_gateway


def test_build_gateway_wires_the_url_and_the_cloud_key(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LMSTUDIO_BASE_URL", "http://lmstudio.test:9999/v1")
    monkeypatch.setenv("PROPULSE_ANTHROPIC_API_KEY", "  sk-ant-wired \n")
    local_seen: list[httpx.Request] = []
    cloud_seen: list[httpx2.Request] = []

    def local(request: httpx.Request) -> httpx.Response:
        local_seen.append(request)
        return httpx.Response(503)

    def cloud(request: httpx2.Request) -> httpx2.Response:
        cloud_seen.append(request)
        if request.url.path == "/v1/messages/count_tokens":
            return httpx2.Response(200, json={"input_tokens": 12})
        return httpx2.Response(
            200,
            json={
                "id": "msg_01",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5",
                "content": [{"type": "text", "text": VALID}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    ledger = InMemoryLedger()
    gateway = build_gateway(
        Settings(),
        ledger=ledger,
        lmstudio_transport=httpx.MockTransport(local),
        anthropic_http_client=httpx2.Client(transport=httpx2.MockTransport(cloud)),
    )

    assert gateway.provider(Provider.ANTHROPIC).enabled
    assert gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30).score == 91
    assert len(local_seen) == 3
    assert {(r.url.host, r.url.port, r.url.path) for r in local_seen} == {
        ("lmstudio.test", 9999, "/v1/chat/completions")
    }
    count, request = cloud_seen
    assert count.url.path == "/v1/messages/count_tokens"
    assert request.headers["x-api-key"] == "sk-ant-wired"
    [entry] = ledger.entries
    assert (entry.provider, entry.input_tokens, entry.output_tokens) == ("anthropic", 1, 1)
    [audit] = sink.entries
    assert audit.provider == "anthropic"
    assert audit.payload["endpoint_host"] == "api.anthropic.com"
    assert "endpoint" not in audit.payload
    gateway.close()


def test_build_gateway_without_a_key_disables_the_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama.test:9999")
    monkeypatch.setenv("LMSTUDIO_BASE_URL", "http://lmstudio.test:1234")

    gateway = build_gateway(Settings(), ledger=InMemoryLedger())

    assert not gateway.provider(Provider.ANTHROPIC).enabled
    ollama = gateway.provider(Provider.OLLAMA)
    assert isinstance(ollama, OllamaProvider)
    assert ollama.base_url == "http://ollama.test:9999"
    lmstudio = gateway.provider(Provider.LMSTUDIO)
    assert isinstance(lmstudio, LmStudioProvider)
    assert lmstudio.base_url == "http://lmstudio.test:1234"
    gateway.close()


def _importer_gateway(local: ScriptedProvider, clock: Clock, *rows: ModelRow) -> Gateway:
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: local,
        Provider.ANTHROPIC: ScriptedProvider(),
    }
    return Gateway(
        routing(*rows), providers, pricing=load_pricing(), ledger=InMemoryLedger(), clock=clock
    )


def test_every_attempt_timing_out_to_the_deadline_is_a_spent_budget(sink: RecordingSink) -> None:
    clock = Clock()
    timeouts = [LlmUnavailable("lmstudio timed out", transient=True) for _ in range(3)]
    local = ScriptedProvider(*timeouts, clock=clock, step=300.0)
    gateway = _importer_gateway(
        local, clock, local_row("CV_IMPORTER", timeout_s=300, max_retries=2)
    )

    with pytest.raises(LlmBudgetSpent) as caught:
        gateway.complete(LlmRole.CV_IMPORTER, MESSAGES, Verdict, timeout_s=900)

    assert caught.value.budget_s == 900
    assert caught.value.transient
    assert str(caught.value) == "the 900s budget for CV_IMPORTER was spent"
    assert caught.value.__notes__ == ["the last attempt failed: lmstudio timed out"]
    assert caught.value.__cause__ is timeouts[-1]
    assert local.calls == [("CV_IMPORTER", 300), ("CV_IMPORTER", 300), ("CV_IMPORTER", 300)]
    [entry] = sink.entries
    assert (entry.event, entry.status) == (FAILED_EVENT, "unavailable")


def test_a_transient_failure_with_budget_left_keeps_its_own_error(sink: RecordingSink) -> None:
    clock = Clock()
    down = [LlmUnavailable("lmstudio is down", transient=True) for _ in range(3)]
    local = ScriptedProvider(*down, clock=clock, step=1.0)
    gateway = _importer_gateway(
        local, clock, local_row("CV_IMPORTER", timeout_s=300, max_retries=2)
    )

    with pytest.raises(LlmUnavailable) as caught:
        gateway.complete(LlmRole.CV_IMPORTER, MESSAGES, Verdict, timeout_s=900)

    assert caught.value is down[-1]
    assert not isinstance(caught.value, LlmBudgetSpent)


class Ticking:
    """A clock that answers ``moments`` in turn, then stays at the last one."""

    def __init__(self, *moments: float) -> None:
        self.moments = list(moments)

    def __call__(self) -> float:
        return self.moments.pop(0) if len(self.moments) > 1 else self.moments[0]


def test_a_budget_spent_between_the_check_and_the_attempt_sends_nothing(
    sink: RecordingSink,
) -> None:
    local = ScriptedProvider(VALID)
    gateway = Gateway(
        load_model_config(),
        {Provider.LMSTUDIO: local, Provider.ANTHROPIC: ScriptedProvider()},
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        clock=Ticking(0.0, 5.0, 10.0),  # started, the loop's check, the attempt
    )

    with pytest.raises(LlmBudgetSpent) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=10)

    assert caught.value.transient
    assert caught.value.budget_s == 10
    assert local.calls == []
    [entry] = sink.entries
    assert (entry.event, entry.status) == (FAILED_EVENT, "unavailable")


def test_a_provider_missing_from_the_gateway_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match=r"JUDGE_CLOUD.*anthropic"):
        Gateway(
            load_model_config(),
            {Provider.LMSTUDIO: ScriptedProvider()},
            pricing=load_pricing(),
            ledger=InMemoryLedger(),
        )


def test_a_budget_spent_before_the_fallback_is_tried_names_no_fallback(
    sink: RecordingSink,
) -> None:
    clock = Clock()
    local = ScriptedProvider(*_transient(3), clock=clock, step=10.0)
    cloud = ScriptedProvider(VALID)

    with pytest.raises(LlmBudgetSpent) as caught:
        _gateway(local, cloud, clock=clock).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert not any("fallback" in note for note in getattr(caught.value, "__notes__", ()))
    assert cloud.calls == []
    [entry] = sink.entries
    assert entry.provider == "lmstudio"
    assert dict(entry.payload or {})["fallback_used"] is False


def test_a_budget_spent_on_the_fallback_names_the_fallback_row(sink: RecordingSink) -> None:
    local = ScriptedProvider(*_transient(3))
    cloud = ScriptedProvider(VALID)
    # started, 3 local checks and attempts, then the cloud check passes and its attempt is late
    clock = Ticking(0.0, 1.0, 1.0, 2.0, 2.0, 3.0, 3.0, 29.0, 30.0)

    with pytest.raises(LlmBudgetSpent) as caught:
        _gateway(local, cloud, clock=clock).complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert "the fallback JUDGE_CLOUD was reached after JUDGE failed" in " ".join(
        caught.value.__notes__
    )
    assert cloud.calls == []
    [entry] = sink.entries
    assert entry.provider == "anthropic"
    assert dict(entry.payload or {})["fallback_used"] is True


def test_the_spent_budget_keeps_the_skipped_fallbacks_no_key_note(sink: RecordingSink) -> None:
    clock = Clock()
    local = ScriptedProvider(*_transient(3), clock=clock, step=10.0)
    cloud = ScriptedProvider(VALID, enabled=False)
    gateway = _gateway(local, cloud, clock=clock)

    with pytest.raises(LlmBudgetSpent) as caught:
        gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    notes = caught.value.__notes__
    assert notes[0] == "the last attempt failed: down"
    assert any("JUDGE_CLOUD" in n and "propulse/anthropic-api-key" in n for n in notes)
    assert cloud.calls == []


def test_a_badly_shaped_conversation_never_reaches_a_local_row(sink: RecordingSink) -> None:
    local = ScriptedProvider(VALID)
    late_system = (*MESSAGES, ChatMessage(role="system", content="late"))

    with pytest.raises(InvalidConversation):
        _gateway(local).complete(LlmRole.SCORER, late_system, Verdict, timeout_s=30)

    assert local.calls == []
    [entry] = sink.entries
    assert (entry.event, entry.status) == (FAILED_EVENT, "invalid_request")


# --------------------------------------------------------------------------- story 4.8 hook


class HostedScripted(ScriptedProvider):
    """A scripted hosted provider: it names the one host it sends to."""

    def __init__(self, *replies: Reply, host: str, usage: object = None) -> None:
        super().__init__(*replies, usage=usage)  # type: ignore[arg-type]
        self.host = host


def test_build_gateway_forwards_the_on_call_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    from propulse.adapters.llm import gateway as gateway_module  # noqa: PLC0415

    seen: list[object] = []
    real_init = gateway_module.Gateway.__init__

    def spy(self: Gateway, *args: object, **kwargs: object) -> None:
        seen.append(kwargs.get("on_call"))
        real_init(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(gateway_module.Gateway, "__init__", spy)

    def hook(record: LlmCallRecord) -> None:
        return None

    build_gateway(Settings(), ledger=InMemoryLedger(), environ={}, on_call=hook).close()
    build_gateway(Settings(), ledger=InMemoryLedger(), environ={}).close()

    assert seen == [hook, None]


def test_a_hosted_fallback_record_names_its_host_its_cost_and_the_fallback() -> None:
    records: list[LlmCallRecord] = []
    config = load_model_config()
    local_attempts = 1 + config.rows["JUDGE"].max_retries
    local = ScriptedProvider(*[LlmUnavailable("down", transient=True)] * local_attempts)
    usage = TokenUsage(input_tokens=1000, output_tokens=200)
    cloud = HostedScripted(VALID, host="api.anthropic.com", usage=usage)
    gateway = Gateway(
        config,
        {Provider.LMSTUDIO: local, Provider.ANTHROPIC: cloud},
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        clock=Clock(),
        on_call=records.append,
    )

    gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, 300)

    [record] = records
    assert record.fallback_used is True
    assert (record.provider, record.endpoint_host, record.endpoint) == (
        "anthropic",
        "api.anthropic.com",
        None,
    )
    assert record.cost_micro_eur > 0
    assert record.usage == usage


def _with_rates(pricing: Pricing, model: str, like: str) -> Pricing:
    """``pricing`` plus ``model``, priced like ``like``."""
    return dataclasses.replace(pricing, models={**pricing.models, model: pricing.rates(like)})


def test_an_openai_compatible_record_names_its_endpoint_and_host() -> None:
    records: list[LlmCallRecord] = []
    base = load_model_config()
    endpoint = Endpoint(
        name="my-llm",
        base_url="https://llm.example.test/v1",
        structured_mode="json_object",
        reasoning_style="none",
        data_policy="test",
    )
    row = base.rows["JUDGE_CLOUD"].model_copy(
        update={
            "name": "SCORER",
            "provider": Provider.OPENAI_COMPATIBLE,
            "endpoint": "my-llm",
            "effort": None,
        }
    )
    config = ModelConfig(rows={**base.rows, "SCORER": row}, endpoints={"my-llm": endpoint})
    client = HostedScripted(VALID, host=endpoint.host, usage=TokenUsage(input_tokens=500))
    gateway = Gateway(
        config,
        {Provider.LMSTUDIO: ScriptedProvider(), Provider.ANTHROPIC: ScriptedProvider()},
        endpoints={"my-llm": client},
        pricing=_with_rates(load_pricing(), "my-llm:claude-opus-5", "claude-opus-5"),
        ledger=InMemoryLedger(),
        clock=Clock(),
        on_call=records.append,
    )

    gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, 300)

    [record] = records
    assert (record.provider, record.endpoint, record.endpoint_host) == (
        "openai_compatible",
        "my-llm",
        "llm.example.test",
    )
    assert record.cost_micro_eur > 0
    assert record.fallback_used is False


@pytest.mark.parametrize(("seconds", "slow"), [(61.0, True), (60.0, False), (1.0, False)])
def test_a_call_over_sixty_seconds_is_tagged_slow_path(
    sink: RecordingSink, seconds: float, slow: bool
) -> None:
    clock = Clock()
    local = ScriptedProvider(VALID, clock=clock, step=seconds)

    _gateway(local, clock=clock).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=120)

    [entry] = sink.entries
    assert entry.event == COMPLETED_EVENT
    assert SLOW_PATH_THRESHOLD_MS == 60_000
    assert (entry.payload or {}).get("slow_path") is (True if slow else None)


def test_a_failed_call_over_sixty_seconds_is_tagged_slow_path(sink: RecordingSink) -> None:
    clock = Clock()
    local = ScriptedProvider(LlmUnavailable("model not pulled"), clock=clock, step=61.0)

    with pytest.raises(LlmUnavailable):
        _gateway(local, clock=clock).complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=120)

    [entry] = sink.entries
    assert entry.event == FAILED_EVENT
    assert entry.duration_ms == 61_000
    assert (entry.payload or {})["slow_path"] is True
