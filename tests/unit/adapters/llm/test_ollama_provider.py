"""The Ollama provider, driven through a fake HTTP transport: never the network."""

import json
from collections.abc import Callable

import httpx
import ollama
import pytest
from pydantic import BaseModel

from propulse.adapters.llm.ollama_provider import OllamaProvider
from propulse.config.models import ModelRow
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage, Provider
from propulse.ports.errors import LlmSchemaViolation, LlmUnavailable
from tests.unit.adapters.llm.support import ignore_usage

BASE = "http://inference.test:11434"
MESSAGES = (
    ChatMessage(role="system", content="Score it."),
    ChatMessage(role="user", content="An offer"),
)
ROW = ModelRow(
    name="SCORER",
    provider=Provider.OLLAMA,
    model="qwen3:14b",
    timeout_s=120,
    max_retries=2,
    temperature=0.0,
    seed=42,
)


class Verdict(BaseModel):
    score: int


type Handler = Callable[[httpx.Request], httpx.Response]


def _reply(content: str, done_reason: str = "stop", **counts: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": ROW.model,
            "created_at": "2026-09-23T08:00:00Z",
            "message": {"role": "assistant", "content": content},
            "done": True,
            "done_reason": done_reason,
            **counts,
        },
    )


def _provider(handler: Handler) -> tuple[OllamaProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return OllamaProvider(BASE, transport=httpx.MockTransport(handle)), seen


def test_the_request_carries_the_schema_as_format_and_the_pinned_options() -> None:
    provider, seen = _provider(lambda _: _reply('{"score": 91}'))

    text = provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert text == '{"score": 91}'
    [request] = seen
    assert str(request.url) == f"{BASE}/api/chat"
    body = json.loads(request.content)
    assert body["model"] == "qwen3:14b"
    assert body["format"] == Verdict.model_json_schema()
    assert body["options"] == {"temperature": 0.0, "seed": 42}
    assert body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "Score it."},
        {"role": "user", "content": "An offer"},
    ]


def test_a_refused_connection_is_transient() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    provider, _ = _provider(refuse)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient


def test_a_timeout_is_transient() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    provider, _ = _provider(slow)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient


@pytest.mark.parametrize(
    ("status", "transient"), [(404, False), (400, False), (429, True), (503, True)]
)
def test_http_errors_map_by_status(status: int, transient: bool) -> None:
    provider, _ = _provider(lambda _: httpx.Response(status, json={"error": "model not found"}))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient is transient
    assert str(status) in str(caught.value)
    assert "model not found" not in str(caught.value)


def test_a_truncated_reply_is_a_schema_violation() -> None:
    provider, _ = _provider(lambda _: _reply('{"score": ', done_reason="length"))

    with pytest.raises(LlmSchemaViolation):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)


def test_an_empty_reply_is_a_schema_violation() -> None:
    provider, _ = _provider(lambda _: _reply(""))

    with pytest.raises(LlmSchemaViolation):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)


def test_a_404_names_the_pull_remedy() -> None:
    provider, _ = _provider(lambda _: httpx.Response(404, json={"error": "model not found"}))

    with pytest.raises(LlmUnavailable, match="ollama pull qwen3:14b"):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not ollama</html>"),
        httpx.Response(200, json=["not", "a", "chat", "response"]),
        httpx.Response(200, json={"message": "no shape"}),
    ],
    ids=["not-json", "a-list", "wrong-shape"],
)
def test_a_200_that_is_not_a_chat_response_is_unavailable_and_final(
    response: httpx.Response,
) -> None:
    provider, _ = _provider(lambda _: response)

    with pytest.raises(LlmUnavailable, match="OLLAMA_BASE_URL") as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient


@pytest.mark.parametrize("url", ["http://[bad", "http://host:99999"])
def test_a_bad_url_is_unavailable_and_final(url: str) -> None:
    provider = OllamaProvider(url, transport=httpx.MockTransport(lambda _: _reply("{}")))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient


def test_a_request_error_is_unavailable_and_final(monkeypatch: pytest.MonkeyPatch) -> None:
    def rejected(self: object, **kwargs: object) -> object:
        raise ollama.RequestError("must provide a model")

    monkeypatch.setattr(ollama.Client, "chat", rejected)
    provider, _ = _provider(lambda _: _reply("{}"))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient


def test_an_in_stream_error_without_status_is_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(self: object, **kwargs: object) -> object:
        raise ollama.ResponseError("runner crashed")

    monkeypatch.setattr(ollama.Client, "chat", failing)
    provider, _ = _provider(lambda _: _reply("{}"))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient
    assert "-1" not in str(caught.value)
    assert "runner crashed" not in str(caught.value)


def test_the_token_counts_are_handed_over_even_for_a_truncated_reply() -> None:
    provider, _ = _provider(lambda _: _reply("{", "length", prompt_eval_count=120, eval_count=40))
    seen: list[TokenUsage] = []

    with pytest.raises(LlmSchemaViolation):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [TokenUsage(input_tokens=120, output_tokens=40)]


def test_missing_counts_are_zero() -> None:
    provider, _ = _provider(lambda _: _reply('{"score": 1}'))
    seen: list[TokenUsage] = []

    provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [TokenUsage()]


def test_local_tokens_are_never_counted() -> None:
    provider, seen = _provider(lambda _: _reply('{"score": 1}'))

    with pytest.raises(LlmUnavailable, match="local"):
        provider.count_tokens(ROW, MESSAGES, Verdict, timeout_s=5)

    assert seen == []
