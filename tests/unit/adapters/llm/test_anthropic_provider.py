"""The Anthropic provider, driven through a fake ``httpx2`` transport: never the network."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import anthropic
import httpx2
import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.adapters.llm.anthropic_provider import NO_KEY, AnthropicProvider
from propulse.adapters.llm.conversation import InvalidConversation
from propulse.adapters.llm.gateway import Gateway, ProviderClient
from propulse.config.models import load_model_config
from propulse.config.pricing import load_pricing
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.ports.errors import LlmRefused, LlmSchemaViolation, LlmUnavailable
from tests.unit.adapters.llm.support import InMemoryLedger, ignore_usage

KEY = "sk-ant-test-key"
MESSAGES = (
    ChatMessage(role="system", content="Judge it."),
    ChatMessage(role="user", content="A draft"),
)
ROW = load_model_config().rows["JUDGE_CLOUD"]


class Verdict(BaseModel):
    score: int


type Handler = Callable[[httpx2.Request], httpx2.Response]


def _message(
    content: list[dict[str, Any]] | None = None,
    stop_reason: str = "end_turn",
    usage: dict[str, Any] | None = None,
) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_01",
            "type": "message",
            "role": "assistant",
            "model": ROW.model,
            "content": [{"type": "text", "text": '{"score": 77}'}] if content is None else content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5} if usage is None else usage,
        },
    )


def _provider(handler: Handler) -> tuple[AnthropicProvider, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    return AnthropicProvider(KEY, http_client=client), seen


def test_the_request_carries_structured_output_and_effort_and_no_sampling() -> None:
    provider, seen = _provider(lambda _: _message())

    text = provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert text == '{"score": 77}'
    [request] = seen
    assert request.url.path == "/v1/messages"
    assert request.headers["x-api-key"] == KEY
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5"
    assert body["max_tokens"] == ROW.max_output_tokens == 16000
    assert body["system"] == "Judge it."
    assert body["messages"] == [{"role": "user", "content": "A draft"}]
    output = body["output_config"]
    assert output["effort"] == "medium"
    assert output["format"]["type"] == "json_schema"
    assert output["format"]["schema"]["properties"].keys() == {"score"}
    for sampling in ("temperature", "seed", "top_p", "top_k"):
        assert sampling not in body


def test_the_first_text_block_is_read() -> None:
    blocks = [
        {"type": "thinking", "thinking": "...", "signature": "sig"},
        {"type": "text", "text": '{"score": 1}'},
        {"type": "text", "text": '{"score": 2}'},
    ]
    provider, _ = _provider(lambda _: _message(blocks))

    assert (
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)
        == '{"score": 1}'
    )


def test_no_text_block_is_a_schema_violation() -> None:
    provider, _ = _provider(lambda _: _message([]))

    with pytest.raises(LlmSchemaViolation):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)


def test_a_refusal_raises_llm_refused() -> None:
    provider, _ = _provider(lambda _: _message([], stop_reason="refusal"))

    with pytest.raises(LlmRefused) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient


def test_max_tokens_is_a_schema_violation() -> None:
    provider, _ = _provider(lambda _: _message(stop_reason="max_tokens"))

    with pytest.raises(LlmSchemaViolation, match="max_tokens"):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)


@pytest.mark.parametrize(
    ("status", "transient"), [(400, False), (401, False), (429, True), (500, True), (529, True)]
)
def test_status_errors_map_most_specific_first(status: int, transient: bool) -> None:
    body = {"type": "error", "error": {"type": "api_error", "message": "prompt echo"}}
    provider, seen = _provider(lambda _: httpx2.Response(status, json=body))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert type(caught.value) is LlmUnavailable
    assert caught.value.transient is transient
    assert str(status) in str(caught.value)
    assert "prompt echo" not in str(caught.value)
    assert len(seen) == 1  # the SDK's own retries are off


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ReadTimeout])
def test_connection_errors_and_timeouts_are_transient(error: type[Exception]) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise error("down", request=request)  # type: ignore[call-arg]

    provider, _ = _provider(fail)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient


@pytest.mark.parametrize("key", [None, "", "   "])
def test_without_a_key_every_call_fails_and_nothing_is_sent(key: str | None) -> None:
    provider = AnthropicProvider(key)

    assert not provider.enabled
    with pytest.raises(LlmUnavailable, match=NO_KEY) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    provider.close()


@pytest.fixture
def no_sink() -> Iterator[None]:
    observability.configure(None)
    yield
    observability.configure(None)


def test_the_gateway_reports_the_missing_keychain_item_on_the_cloud_path(no_sink: None) -> None:
    class DownLocal:
        enabled = True
        requests_sent = 0

        def count_tokens(self, *args: object) -> int:
            raise AssertionError("local calls are never counted")

        def complete(self, *args: object, **kwargs: object) -> str:
            raise LlmUnavailable("local down", transient=True)

    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: DownLocal(),
        Provider.ANTHROPIC: AnthropicProvider(None),
    }
    gateway = Gateway(
        load_model_config(), providers, pricing=load_pricing(), ledger=InMemoryLedger()
    )

    with pytest.raises(LlmUnavailable, match="no Anthropic API key in the keychain"):
        gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=5)


def test_any_other_sdk_error_is_unavailable_and_not_transient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider, seen = _provider(lambda _: _message())
    client = provider._client
    assert client is not None

    def broken(**kwargs: object) -> object:
        raise anthropic.AnthropicError("prompt echo")

    monkeypatch.setattr(client.messages, "create", broken)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert "prompt echo" not in str(caught.value)
    assert seen == []
    provider.close()


def test_a_schema_the_sdk_cannot_convert_is_unavailable_and_nothing_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(schema: object) -> object:
        raise TypeError("unsupported")

    monkeypatch.setattr(anthropic, "transform_schema", refuse)
    provider, seen = _provider(lambda _: _message())

    with pytest.raises(LlmUnavailable, match="Verdict") as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert seen == []
    assert provider.requests_sent == 0


@pytest.mark.parametrize(
    "messages",
    [
        (),
        (ChatMessage(role="system", content="only system"),),
        (ChatMessage(role="user", content="a"), ChatMessage(role="assistant", content="b")),
        (
            ChatMessage(role="user", content="a"),
            ChatMessage(role="system", content="late"),
            ChatMessage(role="user", content="c"),
        ),
    ],
    ids=["empty", "system-only", "ends-with-assistant", "late-system"],
)
def test_a_badly_shaped_conversation_is_a_caller_bug_raised_before_sending(
    messages: tuple[ChatMessage, ...],
) -> None:
    provider, seen = _provider(lambda _: _message())

    with pytest.raises(InvalidConversation):
        provider.complete(ROW, messages, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert isinstance(InvalidConversation(), ValueError)
    assert seen == []


def test_several_leading_system_turns_are_joined() -> None:
    provider, seen = _provider(lambda _: _message())
    messages = (
        ChatMessage(role="system", content="one"),
        ChatMessage(role="system", content="two"),
        ChatMessage(role="user", content="u"),
        ChatMessage(role="assistant", content="a"),
        ChatMessage(role="user", content="v"),
    )

    provider.complete(ROW, messages, Verdict, timeout_s=5, on_usage=ignore_usage)

    body = json.loads(seen[0].content)
    assert body["system"] == "one\n\ntwo"
    assert [turn["role"] for turn in body["messages"]] == ["user", "assistant", "user"]


def test_the_key_is_stripped_before_use() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return _message()

    client = httpx2.Client(transport=httpx2.MockTransport(handle))
    provider = AnthropicProvider("  sk-ant-padded\n", http_client=client)

    provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert seen[0].headers["x-api-key"] == "sk-ant-padded"


# --------------------------------------------------------------------------- cost metering


def _counting(count: int, reply: httpx2.Response) -> Handler:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/messages/count_tokens":
            return httpx2.Response(200, json={"input_tokens": count})
        return reply

    return handle


def test_count_tokens_counts_the_same_request_and_sends_no_message() -> None:
    provider, seen = _provider(_counting(1234, _message()))

    assert provider.count_tokens(ROW, MESSAGES, Verdict, timeout_s=5) == 1234

    [request] = seen
    assert request.url.path == "/v1/messages/count_tokens"
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5"
    assert body["system"] == "Judge it."
    assert body["messages"] == [{"role": "user", "content": "A draft"}]
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "max_tokens" not in body
    assert provider.requests_sent == 0


@pytest.mark.parametrize(("status", "transient"), [(429, True), (503, True), (400, False)])
def test_count_tokens_maps_errors_like_the_request(status: int, transient: bool) -> None:
    provider, _ = _provider(lambda _: httpx2.Response(status, json={}))

    with pytest.raises(LlmUnavailable, match=f"HTTP {status}") as caught:
        provider.count_tokens(ROW, MESSAGES, Verdict, timeout_s=5)

    assert caught.value.transient is transient


def test_count_tokens_without_a_key_sends_nothing() -> None:
    with pytest.raises(LlmUnavailable, match=NO_KEY):
        AnthropicProvider(None).count_tokens(ROW, MESSAGES, Verdict, timeout_s=5)


def test_max_tokens_comes_from_the_row() -> None:
    provider, seen = _provider(lambda _: _message())
    row = ROW.model_copy(update={"max_output_tokens": 2048})

    provider.complete(row, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert json.loads(seen[0].content)["max_tokens"] == 2048


def test_the_usage_is_handed_over_with_the_cache_counts() -> None:
    usage = {
        "input_tokens": 7000,
        "output_tokens": 4000,
        "cache_read_input_tokens": 300,
        "cache_creation_input_tokens": 200,
    }
    provider, _ = _provider(lambda _: _message(usage=usage))
    seen: list[TokenUsage] = []

    provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [
        TokenUsage(
            input_tokens=7000, output_tokens=4000, cache_read_tokens=300, cache_write_tokens=200
        )
    ]


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_a_refused_or_truncated_reply_is_still_metered(stop_reason: str) -> None:
    provider, _ = _provider(lambda _: _message(stop_reason=stop_reason))
    seen: list[TokenUsage] = []

    with pytest.raises((LlmRefused, LlmSchemaViolation)):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [TokenUsage(input_tokens=10, output_tokens=5)]


@pytest.mark.parametrize(
    ("failure", "billed"),
    [
        (httpx2.ReadTimeout("read"), True),
        (httpx2.RemoteProtocolError("dropped"), True),
        (httpx2.ConnectError("refused"), False),
        (httpx2.ConnectTimeout("connect"), False),
        (httpx2.PoolTimeout("pool"), False),
    ],
    ids=["read-timeout", "dropped", "connect-refused", "connect-timeout", "pool-timeout"],
)
def test_a_request_lost_after_connecting_reports_no_usage_as_none(
    failure: Exception, billed: bool
) -> None:
    def fail(request: httpx2.Request) -> httpx2.Response:
        raise failure

    provider, _ = _provider(fail)
    seen: list[TokenUsage | None] = []

    with pytest.raises(LlmUnavailable):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == ([None] if billed else [])


@pytest.mark.parametrize(
    ("status", "billed"), [(500, True), (529, True), (429, False), (400, False)]
)
def test_only_a_5xx_status_reports_no_usage_as_none(status: int, billed: bool) -> None:
    provider, _ = _provider(lambda _: httpx2.Response(status, json={}))
    seen: list[TokenUsage | None] = []

    with pytest.raises(LlmUnavailable):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == ([None] if billed else [])
