"""The OpenAI-compatible provider, alone and behind the gateway, over a fake transport only."""

import json
import math
from collections.abc import Callable, Iterator
from decimal import Decimal
from types import MappingProxyType

import httpx
import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.adapters.llm.gateway import COMPLETED_EVENT, FAILED_EVENT, Gateway, ProviderClient
from propulse.adapters.llm.lmstudio_provider import LmStudioProvider
from propulse.adapters.llm.openai_chat import SCHEMA_INSTRUCTION
from propulse.adapters.llm.openai_compatible_provider import OpenAICompatibleProvider
from propulse.adapters.llm.strict_schema import strict_schema
from propulse.config.models import ModelConfig, ModelRow
from propulse.config.pricing import Pricing
from propulse.config.providers import Endpoint
from propulse.domain.cost import ModelRates, TokenUsage, project_cost
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.observability import AuditEntry
from propulse.ports.errors import (
    CostCapExceeded,
    LlmRefused,
    LlmSchemaViolation,
    LlmUnavailable,
)
from tests.unit.adapters.llm.support import (
    InMemoryLedger,
    ScriptedProvider,
    ignore_usage,
    local_row,
)

KEY = "sk-test-SECRET-never-logged"
KEY_VARIABLE = "PROPULSE_LLM_KEY_ACME"
BASE = "https://api.acme.test/compat/v1"
CHAT_URL = f"{BASE}/chat/completions"
HOST = "api.acme.test"
SECRET_PROMPT = "Bruno's CV says: led the RAG platform at ACME"
MESSAGES = (
    ChatMessage(role="system", content="Score it."),
    ChatMessage(role="user", content=SECRET_PROMPT),
)
VALID = json.dumps({"score": 91})
USAGE = {"prompt_tokens": 1000, "completion_tokens": 200}
RATES = ModelRates(
    input_per_mtok=Decimal(2),
    output_per_mtok=Decimal(8),
    cache_read_per_mtok=Decimal(2),
    cache_write_per_mtok=Decimal(2),
)
CAP = 10_000_000


class Verdict(BaseModel):
    score: int


type Handler = Callable[[httpx.Request], httpx.Response]


def endpoint(**overrides: object) -> Endpoint:
    keys: dict[str, object] = {
        "name": "acme",
        "base_url": BASE,
        "structured_mode": "strict_schema",
        "reasoning_style": "reasoning_effort",
        "data_policy": "test only",
    }
    keys.update(overrides)
    return Endpoint.model_validate(keys)


def hosted_row(name: str = "SCORER", **overrides: object) -> ModelRow:
    keys: dict[str, object] = {
        "name": name,
        "provider": Provider.OPENAI_COMPATIBLE,
        "endpoint": "acme",
        "model": "gpt-x",
        "timeout_s": 60,
        "max_retries": 1,
        "max_output_tokens": 500,
    }
    keys.update(overrides)
    return ModelRow.model_validate(keys)


def _reply(
    content: str | None, finish_reason: str = "stop", usage: dict[str, int] | None = None
) -> httpx.Response:
    body: dict[str, object] = {
        "choices": [{"index": 0, "message": {"content": content}, "finish_reason": finish_reason}]
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def _replies(*items: httpx.Response | Exception) -> Handler:
    queue = list(items)

    def handle(request: httpx.Request) -> httpx.Response:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handle


def _provider(
    handler: Handler, *, key: str | None = KEY, **overrides: object
) -> tuple[OpenAICompatibleProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    provider = OpenAICompatibleProvider(
        endpoint(**overrides), key, transport=httpx.MockTransport(handle)
    )
    return provider, seen


def _body(request: httpx.Request) -> dict[str, object]:
    body = json.loads(request.content)
    assert isinstance(body, dict)
    return body


# --------------------------------------------------------------------------- the request


def test_a_strict_request_posts_the_schema_with_a_bearer_key() -> None:
    provider, seen = _provider(lambda _: _reply(VALID))

    text = provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    assert text == VALID
    [request] = seen
    assert (request.method, str(request.url)) == ("POST", CHAT_URL)
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = _body(request)
    assert body["model"] == "gpt-x"
    assert body["messages"] == [m.model_dump() for m in MESSAGES]
    assert body["max_tokens"] == 500
    assert body["stream"] is False
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "Verdict",
            "strict": True,
            "schema": strict_schema(Verdict.model_json_schema()),
        },
    }
    for absent in ("temperature", "seed", "reasoning_effort", "max_completion_tokens"):
        assert absent not in body


def test_sampling_and_the_max_tokens_field_follow_the_row_and_the_endpoint() -> None:
    provider, seen = _provider(lambda _: _reply(VALID), max_tokens_field="max_completion_tokens")
    row = hosted_row(temperature=0.2, seed=7)

    provider.complete(row, MESSAGES, Verdict, 5, on_usage=ignore_usage)

    body = _body(seen[0])
    assert (body["temperature"], body["seed"]) == (0.2, 7)
    assert body["max_completion_tokens"] == 500
    assert "max_tokens" not in body


def test_json_object_mode_appends_the_schema_to_the_system_message() -> None:
    provider, seen = _provider(lambda _: _reply(VALID), structured_mode="json_object")

    provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    body = _body(seen[0])
    assert body["response_format"] == {"type": "json_object"}
    system, user = body["messages"]  # type: ignore[misc]
    assert system["role"] == "system"
    assert system["content"].startswith("Score it.\n\n")
    schema = json.dumps(Verdict.model_json_schema(), ensure_ascii=False, sort_keys=True)
    assert system["content"].endswith(SCHEMA_INSTRUCTION.format(schema=schema))
    assert user == MESSAGES[1].model_dump()


def test_json_object_mode_opens_with_the_schema_when_there_is_no_system_message() -> None:
    provider, seen = _provider(lambda _: _reply(VALID), structured_mode="json_object")

    provider.complete(hosted_row(), MESSAGES[1:], Verdict, 5, on_usage=ignore_usage)

    first, second = _body(seen[0])["messages"]  # type: ignore[misc]
    assert first["role"] == "system" and "JSON Schema" in first["content"]
    assert second == MESSAGES[1].model_dump()


@pytest.mark.parametrize(
    ("style", "effort", "fields"),
    [
        ("reasoning_effort", "none", {"reasoning_effort": "none"}),
        ("reasoning_effort", "low", {"reasoning_effort": "low"}),
        ("reasoning_effort", "medium", {"reasoning_effort": "medium"}),
        ("reasoning_effort", "high", {"reasoning_effort": "high"}),
        ("enable_thinking", "none", {"enable_thinking": False}),
        ("enable_thinking", "high", {"enable_thinking": True}),
        ("thinking", "none", {"thinking": {"type": "disabled"}}),
        ("thinking", "high", {"thinking": {"type": "enabled"}}),
        ("none", None, {}),
        ("reasoning_effort", None, {}),
    ],
)
def test_the_effort_is_sent_in_the_endpoint_style(
    style: str, effort: str | None, fields: dict[str, object]
) -> None:
    provider, seen = _provider(lambda _: _reply(VALID), reasoning_style=style)

    provider.complete(hosted_row(effort=effort), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    body = _body(seen[0])
    sent = {k: body[k] for k in ("reasoning_effort", "enable_thinking", "thinking") if k in body}
    assert sent == fields


@pytest.mark.parametrize("effort", ["none", "high"])
def test_lm_studio_sends_the_effort_as_reasoning_effort(effort: str) -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _reply(VALID)

    transport = httpx.MockTransport(handle)
    provider = LmStudioProvider("http://lmstudio.test:1234", transport=transport)
    provider.complete(
        local_row("SCORER", effort=effort), MESSAGES, Verdict, 5, on_usage=ignore_usage
    )
    provider.complete(local_row("SCORER"), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    assert _body(seen[0])["reasoning_effort"] == effort
    assert "reasoning_effort" not in _body(seen[1])


def test_the_input_is_estimated_as_the_sent_body_bytes_over_three() -> None:
    provider, seen = _provider(lambda _: _reply(VALID))
    row = hosted_row()

    counted = provider.count_tokens(row, MESSAGES, Verdict, 5)
    assert seen == []  # counting sends nothing
    provider.complete(row, MESSAGES, Verdict, 5, on_usage=ignore_usage)

    [sent] = seen
    assert counted == math.ceil(len(sent.content) / 3)  # the bytes httpx actually sent
    serialized = json.dumps(provider.body(row, MESSAGES, Verdict), ensure_ascii=False)
    assert len(sent.content) < len(serialized.encode("utf-8"))  # compact, not the default


# --------------------------------------------------------------------------- the reply


def test_the_usage_is_handed_over_before_the_reply_is_checked() -> None:
    provider, _ = _provider(lambda _: _reply(None, usage=USAGE))
    usages: list[TokenUsage | None] = []

    with pytest.raises(LlmSchemaViolation, match="no content"):
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=usages.append)

    assert usages == [TokenUsage(input_tokens=1000, output_tokens=200)]


def test_a_truncated_reply_is_a_schema_violation() -> None:
    provider, _ = _provider(lambda _: _reply('{"score": 9', finish_reason="length"))

    with pytest.raises(LlmSchemaViolation, match="length limit"):
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)


def _refusing(refusal: str | None, finish_reason: str) -> httpx.Response:
    body = {
        "choices": [
            {
                "message": {"content": None, "refusal": refusal},
                "finish_reason": finish_reason,
            }
        ],
        "usage": USAGE,
    }
    return httpx.Response(200, json=body)


@pytest.mark.parametrize(
    ("refusal", "finish_reason"),
    [(f"I will not help with {SECRET_PROMPT}", "stop"), (None, "content_filter")],
)
def test_a_refusal_or_a_content_filter_stop_is_a_refusal(
    refusal: str | None, finish_reason: str
) -> None:
    provider, _ = _provider(lambda _: _refusing(refusal, finish_reason))
    usages: list[TokenUsage | None] = []

    with pytest.raises(LlmRefused) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=usages.append)

    assert "acme" in str(caught.value)
    assert SECRET_PROMPT not in str(caught.value)
    assert usages == [TokenUsage(input_tokens=1000, output_tokens=200)]  # still metered


@pytest.mark.parametrize(("refusal", "finish_reason"), [("no", "stop"), (None, "content_filter")])
def test_a_refusal_is_never_retried_or_rerouted(
    sink: "RecordingSink", refusal: str | None, finish_reason: str
) -> None:
    own = hosted_row("SCORER", fallback="SCORER_BACKUP")
    backup = hosted_row("SCORER_BACKUP")
    gateway, _, seen, _ = _gateway(lambda _: _refusing(refusal, finish_reason), own, backup)

    with pytest.raises(LlmRefused):
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert len(seen) == 1
    [audit] = sink.entries
    assert audit.status == "refused"


def test_a_body_that_is_not_a_completion_is_unavailable_and_not_transient() -> None:
    provider, _ = _provider(lambda _: httpx.Response(200, json={"echo": SECRET_PROMPT}))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert SECRET_PROMPT not in str(caught.value)


@pytest.mark.parametrize(("status", "transient"), [(429, True), (503, True), (500, True)])
def test_throttling_and_server_errors_are_transient(status: int, transient: bool) -> None:
    provider, _ = _provider(lambda _: httpx.Response(status))
    usages: list[TokenUsage | None] = []

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=usages.append)

    assert caught.value.transient is transient
    assert usages == ([None] if status >= 500 else [])  # a 5xx may have been billed


@pytest.mark.parametrize("status", [400, 401, 403, 404, 307])
def test_other_statuses_name_the_endpoint_and_status_never_the_key(status: int) -> None:
    response = httpx.Response(status, headers={"location": "https://elsewhere.test/"})
    provider, seen = _provider(lambda _: response)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    message = str(caught.value)
    assert not caught.value.transient
    assert "acme" in message and str(status) in message
    assert KEY not in message
    assert len(seen) == 1  # a redirect is never followed


@pytest.mark.parametrize(
    ("error", "sent"),
    [
        (httpx.ConnectError("refused"), False),
        (httpx.ConnectTimeout("slow to connect"), False),
        (httpx.PoolTimeout("no connection free"), False),
        (httpx.UnsupportedProtocol("ftp"), False),
        (httpx.ReadTimeout("slow"), True),
        (httpx.RemoteProtocolError("dropped"), True),
    ],
)
def test_a_transport_error_is_transient_and_only_a_sent_one_may_be_billed(
    error: Exception, sent: bool
) -> None:
    usages: list[TokenUsage | None] = []
    provider, _ = _provider(_replies(error))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=usages.append)

    assert caught.value.transient
    assert usages == ([None] if sent else [])


def test_a_reply_that_cannot_be_decoded_was_sent_and_names_the_reply() -> None:
    def garbled(request: httpx.Request) -> httpx.Response:
        stream = httpx.ByteStream(b"not gzip")  # decoded only when the client reads it
        return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream)

    provider, _ = _provider(garbled)
    usages: list[TokenUsage | None] = []

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=usages.append)

    assert usages == [None]
    assert "decoded" in str(caught.value)
    assert "base_url" not in str(caught.value)


@pytest.mark.parametrize("key", [None, "", "   "])
def test_without_a_key_nothing_is_sent_and_the_variable_is_named(key: str | None) -> None:
    provider, seen = _provider(lambda _: _reply(VALID), key=key)

    assert not provider.enabled
    for call in (
        lambda: provider.count_tokens(hosted_row(), MESSAGES, Verdict, 5),
        lambda: provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage),
    ):
        with pytest.raises(LlmUnavailable, match=KEY_VARIABLE) as caught:
            call()
        assert not caught.value.transient
    assert seen == []


# --------------------------------------------------------------------------- behind the gateway


class RecordingSink:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _pricing(cap: int = CAP) -> Pricing:
    return Pricing(
        eur_per_usd=Decimal(1),
        cap_micro_eur=cap,
        models=MappingProxyType({"acme:gpt-x": RATES}),
    )


def _gateway(
    handler: Handler,
    *rows: ModelRow,
    key: str | None = KEY,
    ledger: InMemoryLedger | None = None,
    cap: int = CAP,
    providers: dict[Provider, ProviderClient] | None = None,
    **overrides: object,
) -> tuple[Gateway, OpenAICompatibleProvider, list[httpx.Request], InMemoryLedger]:
    provider, seen = _provider(handler, key=key, **overrides)
    table = {role.value: local_row(role.value) for role in LlmRole}
    table.update({row.name: row for row in rows or (hosted_row(),)})
    config = ModelConfig(
        rows=MappingProxyType(table), endpoints=MappingProxyType({"acme": provider.endpoint})
    )
    books = ledger if ledger is not None else InMemoryLedger()
    gateway = Gateway(
        config,
        providers or {Provider.LMSTUDIO: ScriptedProvider()},
        endpoints={"acme": provider},
        pricing=_pricing(cap),
        ledger=books,
    )
    return gateway, provider, seen, books


def test_a_strict_reply_is_validated_priced_and_audited_with_the_host(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway, _, seen, ledger = _gateway(lambda _: _reply(VALID, usage=USAGE))

    result = gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert result == Verdict(score=91)
    assert len(seen) == 1
    [entry] = ledger.entries
    assert (entry.provider, entry.model) == ("openai_compatible", "gpt-x")
    assert entry.endpoint == "acme"  # the ledger records where the spend went (story 2.12)
    assert (entry.input_tokens, entry.output_tokens) == (1000, 200)
    assert entry.cost_micro_eur == 1000 * 2 + 200 * 8  # USD 1:1 EUR, per million tokens
    assert not entry.estimated
    [audit] = sink.entries
    assert audit.event == COMPLETED_EVENT
    assert (audit.provider, audit.model) == ("openai_compatible", "gpt-x")
    assert audit.payload["endpoint_host"] == HOST
    assert audit.payload["endpoint"] == "acme"
    assert audit.cost_micro_eur == entry.cost_micro_eur
    out = capsys.readouterr().out
    assert KEY not in out and SECRET_PROMPT not in out


def test_a_json_object_mismatch_is_retried_then_fails(sink: RecordingSink) -> None:
    handler = _replies(
        _reply('{"score": "high"}', usage=USAGE), _reply('{"grade": 1}', usage=USAGE)
    )
    gateway, _, seen, ledger = _gateway(handler, structured_mode="json_object")

    with pytest.raises(LlmSchemaViolation):
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert len(seen) == 2  # the row allows one retry
    assert len(ledger.entries) == 2
    [audit] = sink.entries
    assert audit.event == FAILED_EVENT
    assert audit.payload["endpoint_host"] == HOST


def test_a_json_object_reply_that_matches_is_validated_like_a_strict_one() -> None:
    gateway, _, _, _ = _gateway(lambda _: _reply(VALID, usage=USAGE), structured_mode="json_object")

    assert gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30) == Verdict(score=91)


def test_a_missing_key_on_the_role_row_sends_nothing(sink: RecordingSink) -> None:
    gateway, _, seen, ledger = _gateway(lambda _: _reply(VALID), key=None)

    with pytest.raises(LlmUnavailable, match=KEY_VARIABLE) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert not caught.value.transient
    assert seen == []
    assert ledger.entries == []
    assert gateway.meter.reserved == 0


def test_a_fallback_endpoint_without_a_key_is_skipped_with_a_note() -> None:
    own = local_row("SCORER", fallback="SCORER_HOSTED")
    failing = _Local(LlmSchemaViolation("off schema"))  # the local row fails every attempt
    gateway, _, seen, _ = _gateway(
        lambda _: _reply(VALID),
        own,
        hosted_row("SCORER_HOSTED"),
        key=None,
        providers={Provider.LMSTUDIO: failing},
    )

    with pytest.raises(LlmSchemaViolation) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert seen == []
    notes = " ".join(getattr(caught.value, "__notes__", ()))
    assert "SCORER_HOSTED" in notes and KEY_VARIABLE in notes


def test_the_cap_refuses_the_projection_before_anything_is_sent() -> None:
    ledger = InMemoryLedger()
    gateway, provider, seen, _ = _gateway(lambda _: _reply(VALID), ledger=ledger, cap=1000)

    with pytest.raises(CostCapExceeded):
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert seen == []
    counted = provider.count_tokens(hosted_row(), MESSAGES, Verdict, 5)
    assert project_cost(RATES, Decimal(1), counted, 500) > 1000


def test_a_reply_without_usage_records_the_projection_as_an_estimate() -> None:
    gateway, provider, _, ledger = _gateway(lambda _: _reply(VALID))

    gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    [entry] = ledger.entries
    assert entry.endpoint == "acme"
    counted = provider.count_tokens(hosted_row(), MESSAGES, Verdict, 5)
    assert entry.estimated
    assert entry.cost_micro_eur == project_cost(RATES, Decimal(1), counted, 500)
    assert entry.input_tokens == counted


@pytest.mark.parametrize(
    "body", [b"<html>a gateway page</html>", b'{"choices": "none"}'], ids=["html", "wrong-shape"]
)
def test_a_200_that_is_not_a_chat_completion_is_recorded_at_its_projection(body: bytes) -> None:
    gateway, provider, _, ledger = _gateway(lambda _: httpx.Response(200, content=body))

    with pytest.raises(LlmUnavailable, match="not a chat completion"):
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    [entry] = ledger.entries  # answered 200: it may be billed
    counted = provider.count_tokens(hosted_row(), MESSAGES, Verdict, 5)
    assert entry.estimated
    assert entry.cost_micro_eur == project_cost(RATES, Decimal(1), counted, 500)


def test_a_200_that_is_not_a_chat_completion_reports_no_usage() -> None:
    provider, _ = _provider(lambda _: httpx.Response(200, text="<html>x</html>"))
    seen: list[TokenUsage | None] = []

    with pytest.raises(LlmUnavailable):
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=seen.append)

    assert seen == [None]


def test_throttling_is_retried_per_row_then_fails_transient() -> None:
    gateway, _, seen, _ = _gateway(_replies(httpx.Response(429), httpx.Response(503)))

    with pytest.raises(LlmUnavailable) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert caught.value.transient
    assert len(seen) == 2


def test_an_auth_failure_is_not_retried_and_never_reaches_the_fallback() -> None:
    own = hosted_row("SCORER", fallback="SCORER_BACKUP")
    backup = hosted_row("SCORER_BACKUP")
    gateway, _, seen, _ = _gateway(lambda _: httpx.Response(401), own, backup)

    with pytest.raises(LlmUnavailable) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert not caught.value.transient
    assert len(seen) == 1
    assert "401" in str(caught.value) and KEY not in str(caught.value)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_names_its_variable_and_the_command_never_the_key(status: int) -> None:
    provider, _ = _provider(lambda _: httpx.Response(status))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    message = str(caught.value)
    assert f"answered HTTP {status}" in message
    assert KEY_VARIABLE in message
    assert "`uv run python -m companion key set acme`" in message
    assert KEY not in message


def test_another_refusal_names_no_key_remedy() -> None:
    provider, _ = _provider(lambda _: httpx.Response(400))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(hosted_row(), MESSAGES, Verdict, 5, on_usage=ignore_usage)

    assert str(caught.value).endswith("answered HTTP 400")


def test_the_gateway_names_the_hosted_hosts_it_can_reach() -> None:
    gateway, _, _, _ = _gateway(lambda _: _reply(VALID))

    assert gateway.hosted_hosts() == frozenset({HOST})


class _Local:
    """A local provider that always fails with ``error``."""

    enabled = True

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.requests_sent = 0

    def count_tokens(self, *args: object) -> int:
        raise AssertionError("a local row is never counted")

    def complete(self, *args: object, **kwargs: object) -> str:
        self.requests_sent += 1
        raise self.error
