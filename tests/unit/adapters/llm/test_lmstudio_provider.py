"""The LM Studio provider, driven through a fake HTTP transport: never the network."""

import json
from collections.abc import Callable, Iterator, Sequence

import httpx
import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.adapters.llm.gateway import COMPLETED_EVENT, Gateway, ProviderClient
from propulse.adapters.llm.lmstudio_provider import LmStudioProvider, response_format
from propulse.adapters.llm.strict_schema import strict_schema
from propulse.config.models import ModelConfig, ModelRow, load_model_config
from propulse.config.pricing import load_pricing
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.observability import AuditEntry
from propulse.ports.errors import LlmSchemaViolation, LlmUnavailable
from tests.unit.adapters.llm.support import InMemoryLedger, ignore_usage

BASE = "http://lmstudio.test:1234"
CHAT_URL = f"{BASE}/v1/chat/completions"
SECRET_PROMPT = "Bruno's CV says: led the RAG platform at ACME"
MESSAGES = (
    ChatMessage(role="system", content="Score it."),
    ChatMessage(role="user", content=SECRET_PROMPT),
)
ROW = ModelRow(
    name="SCORER",
    provider=Provider.LMSTUDIO,
    model="qwen/qwen3-14b",
    timeout_s=120,
    max_retries=2,
    temperature=0.0,
    seed=42,
)
JUDGE_ROW = ROW.model_copy(update={"name": "JUDGE", "fallback": "JUDGE_CLOUD"})
CLOUD_ROW = ModelRow(
    name="JUDGE_CLOUD",
    provider=Provider.ANTHROPIC,
    model="claude-opus-5",
    effort="medium",
    timeout_s=180,
    max_retries=1,
)
CONFIG = ModelConfig(rows={row.name: row for row in (ROW, JUDGE_ROW, CLOUD_ROW)})
VALID = json.dumps({"score": 91})


class Verdict(BaseModel):
    score: int


type Handler = Callable[[httpx.Request], httpx.Response]


def _reply(
    content: str | None,
    finish_reason: str = "stop",
    usage: dict[str, int | None] | None = None,
) -> httpx.Response:
    body: dict[str, object] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": ROW.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def _provider(
    handler: Handler, base_url: str = BASE
) -> tuple[LmStudioProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return LmStudioProvider(base_url, transport=httpx.MockTransport(handle)), seen


def _replies(*responses: httpx.Response | Exception) -> Handler:
    queue = list(responses)

    def handle(request: httpx.Request) -> httpx.Response:
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handle


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


# --------------------------------------------------------------------------- the provider


def test_the_shipped_routing_sends_every_local_role_to_lm_studio() -> None:
    config = load_model_config()

    for role in LlmRole:
        row = config.for_role(role)
        assert (row.provider, row.model) == (Provider.LMSTUDIO, "openai/gpt-oss-20b")


def test_the_request_carries_the_strict_schema_and_the_pinned_sampling() -> None:
    provider, seen = _provider(lambda _: _reply(VALID))

    text = provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert text == VALID
    [request] = seen
    assert request.method == "POST"
    assert str(request.url) == CHAT_URL
    body = json.loads(request.content)
    assert body["model"] == "qwen/qwen3-14b"
    assert body["temperature"] == 0.0
    assert body["seed"] == 42
    assert body["stream"] is False
    assert body["messages"] == [
        {"role": "system", "content": "Score it."},
        {"role": "user", "content": SECRET_PROMPT},
    ]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "Verdict",
            "strict": True,
            "schema": strict_schema(Verdict.model_json_schema()),
        },
    }
    assert body["response_format"] == response_format(Verdict)
    assert provider.requests_sent == 1
    assert provider.enabled


def test_only_the_scheme_host_and_port_of_the_base_url_are_used() -> None:
    provider, seen = _provider(lambda _: _reply(VALID), base_url=f"{BASE}/v1/")

    provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert str(seen[0].url) == CHAT_URL


def test_the_usage_is_handed_over() -> None:
    usage = {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160}
    provider, _ = _provider(lambda _: _reply(VALID, usage=usage))
    seen: list[TokenUsage | None] = []

    provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [TokenUsage(input_tokens=120, output_tokens=40)]


def test_a_reply_without_usage_hands_over_none() -> None:
    provider, _ = _provider(lambda _: _reply(VALID))
    seen: list[TokenUsage | None] = []

    provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [None]


def test_a_truncated_reply_is_a_schema_violation_after_its_usage() -> None:
    usage = {"prompt_tokens": 10, "completion_tokens": 4}
    provider, _ = _provider(lambda _: _reply('{"score": ', "length", usage))
    seen: list[TokenUsage | None] = []

    with pytest.raises(LlmSchemaViolation, match="length limit"):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append)

    assert seen == [TokenUsage(input_tokens=10, output_tokens=4)]


@pytest.mark.parametrize("content", ["", None])
def test_an_empty_reply_is_a_schema_violation(content: str | None) -> None:
    provider, _ = _provider(lambda _: _reply(content))

    with pytest.raises(LlmSchemaViolation, match="no content"):
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError("refused"),
        httpx.ReadTimeout("slow"),
        httpx.RemoteProtocolError("dropped"),
    ],
    ids=["refused", "timeout", "dropped"],
)
def test_connection_failures_are_transient(error: httpx.TransportError) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        error.request = request
        raise error

    provider, _ = _provider(fail)

    with pytest.raises(LlmUnavailable, match="could not be reached") as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient


@pytest.mark.parametrize("status", [429, 500, 503])
def test_busy_or_failing_servers_are_transient(status: int) -> None:
    provider, _ = _provider(lambda _: httpx.Response(status, json={"error": SECRET_PROMPT}))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert caught.value.transient
    assert str(status) in str(caught.value)
    assert SECRET_PROMPT not in str(caught.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            404,
            json={
                "error": {
                    "message": 'Model "qwen/qwen3-14b" not found. Load it first.',
                    "type": "invalid_request_error",
                }
            },
        ),
        httpx.Response(
            400,
            json={
                "error": {
                    "message": 'Invalid model identifier "qwen/qwen3-14b".',
                    "type": "invalid_request_error",
                    "param": "model",
                    "code": "model_not_found",
                }
            },
        ),
        httpx.Response(400, json={"error": {"message": "No models loaded. Load one first."}}),
        httpx.Response(400, json={"error": "Model qwen/qwen3-14b not found"}),
    ],
    ids=["404-lm-studio", "400-code", "400-no-models-loaded", "400-plain-error"],
)
def test_a_model_that_is_not_loaded_names_the_remedy_and_is_final(
    response: httpx.Response,
) -> None:
    provider, _ = _provider(lambda _: response)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    message = str(caught.value)
    assert "load qwen/qwen3-14b in LM Studio" in message
    assert "models.toml" in message
    assert "Invalid model identifier" not in message


def test_a_bare_404_says_the_url_may_point_at_another_server() -> None:
    provider, _ = _provider(lambda _: httpx.Response(404, text="<html>Not Found</html>"))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    message = str(caught.value)
    assert "LMSTUDIO_BASE_URL may point at another server" in message
    assert "in LM Studio," not in message


@pytest.mark.parametrize(
    "error",
    [
        {"message": "The model does not exist"},
        {"message": "Model not found"},
        {"message": "Invalid model identifier"},
        {"message": "The model is not loaded"},
        {"message": "No models loaded"},
        {"message": "Unknown model qwen/qwen3-14b"},
        {"code": "model_not_found"},
    ],
    ids=[
        "does-not-exist",
        "not-found",
        "invalid-model",
        "not-loaded",
        "no-models-loaded",
        "unknown-model",
        "code-only",
    ],
)
def test_each_unknown_model_signal_gets_the_load_remedy(error: dict[str, str]) -> None:
    provider, _ = _provider(lambda _: httpx.Response(400, json={"error": error}))

    with pytest.raises(LlmUnavailable, match="in LM Studio, or edit models.toml") as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient


@pytest.mark.parametrize(
    "code", [["model_not_found"], {"id": "model_not_found"}, 404], ids=["list", "dict", "int"]
)
def test_a_code_that_is_not_a_string_is_ignored(code: object) -> None:
    body = {"error": {"code": code, "message": "context too long"}}
    provider, _ = _provider(lambda _: httpx.Response(400, json=body))

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert "in LM Studio" not in str(caught.value)


def test_null_usage_fields_count_as_zero() -> None:
    usage = {"prompt_tokens": None, "completion_tokens": 7}
    provider, _ = _provider(lambda _: _reply(VALID, usage=usage))
    seen: list[TokenUsage | None] = []

    assert provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=seen.append) == VALID

    assert seen == [TokenUsage(input_tokens=0, output_tokens=7)]


def test_a_null_for_a_defaulted_field_is_dropped_before_validation() -> None:
    class Entry(BaseModel):
        title: str
        issuer: str = ""

    class Page(BaseModel):
        entries: list[Entry]
        note: str = ""

    reply = json.dumps({"entries": [{"title": "MSc", "issuer": None}], "note": None})
    provider, _ = _provider(lambda _: _reply(reply))

    text = provider.complete(ROW, MESSAGES, Page, timeout_s=5, on_usage=ignore_usage)

    assert Page.model_validate_json(text) == Page(entries=[Entry(title="MSc")])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"error": {"message": f"context too long: {SECRET_PROMPT}"}}),
        httpx.Response(400, text="<html>bad request</html>"),
        httpx.Response(400, json=["not", "an", "error"]),
        httpx.Response(401, json={"error": "unauthorized"}),
        httpx.Response(422, json={"error": {"message": "bad schema"}}),
    ],
    ids=["400-other", "400-html", "400-list", "401", "422"],
)
def test_other_client_errors_are_final_without_the_load_remedy(response: httpx.Response) -> None:
    provider, _ = _provider(lambda _: response)

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert "in LM Studio" not in str(caught.value)
    assert SECRET_PROMPT not in str(caught.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not lm studio</html>"),
        httpx.Response(200, json=["not", "a", "completion"]),
        httpx.Response(200, json={"message": "no choices key"}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"text": "legacy shape"}]}),
    ],
    ids=["html", "a-list", "wrong-shape", "no-choices", "choice-without-message"],
)
def test_a_200_that_is_not_a_chat_completion_names_the_url_setting(
    response: httpx.Response,
) -> None:
    provider, _ = _provider(lambda _: response)

    with pytest.raises(LlmUnavailable, match="LMSTUDIO_BASE_URL") as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert "not lm studio" not in str(caught.value)


@pytest.mark.parametrize("url", ["http://[bad", "ftp://lmstudio.test:1234", "not a url"])
def test_a_bad_url_is_final_and_sends_nothing(url: str) -> None:
    provider, seen = _provider(lambda _: _reply(VALID), base_url=url)

    with pytest.raises(LlmUnavailable, match="LMSTUDIO_BASE_URL") as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient
    assert seen == []
    assert provider.requests_sent == 0


def test_an_out_of_range_port_is_final() -> None:
    provider, _ = _provider(lambda _: _reply(VALID), base_url="http://lmstudio.test:99999")

    with pytest.raises(LlmUnavailable) as caught:
        provider.complete(ROW, MESSAGES, Verdict, timeout_s=5, on_usage=ignore_usage)

    assert not caught.value.transient


def test_local_tokens_are_never_counted() -> None:
    provider, seen = _provider(lambda _: _reply(VALID))

    with pytest.raises(LlmUnavailable, match="local"):
        provider.count_tokens(ROW, MESSAGES, Verdict, timeout_s=5)

    assert seen == []
    assert provider.base_url == BASE


# --------------------------------------------------------------------------- through the gateway


class Cloud:
    """The cloud fallback: counts, then answers ``VALID``; records every request."""

    enabled = True

    def __init__(self) -> None:
        self.requests_sent = 0
        self.rows: list[str] = []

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
        self.rows.append(row.name)
        on_usage(TokenUsage(input_tokens=100, output_tokens=10))
        return VALID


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


def _gateway(
    handler: Handler, ledger: InMemoryLedger | None = None
) -> tuple[Gateway, Cloud, list[httpx.Request]]:
    local, seen = _provider(handler)
    cloud = Cloud()
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: local,
        Provider.ANTHROPIC: cloud,
    }
    gateway = Gateway(
        CONFIG,
        providers,
        pricing=load_pricing(),
        ledger=ledger if ledger is not None else InMemoryLedger(),
    )
    return gateway, cloud, seen


def test_success_is_typed_free_and_audited(sink: RecordingSink) -> None:
    usage = {"prompt_tokens": 120, "completion_tokens": 40}
    ledger = InMemoryLedger({"2000-01": 0})
    gateway, cloud, seen = _gateway(lambda _: _reply(VALID, usage=usage), ledger)

    result = gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert result == Verdict(score=91)
    body = json.loads(seen[0].content)
    assert body["response_format"]["json_schema"]["strict"] is True
    assert (body["temperature"], body["seed"]) == (0.0, 42)
    assert ledger.reads == []  # never counted, never blocked
    [entry] = ledger.entries
    assert (entry.provider, entry.model, entry.cost_micro_eur) == ("lmstudio", ROW.model, 0)
    assert (entry.input_tokens, entry.output_tokens) == (120, 40)
    [audit] = sink.entries
    assert audit.event == COMPLETED_EVENT
    assert audit.provider == "lmstudio"
    assert audit.cost_micro_eur == 0
    assert cloud.requests_sent == 0


def test_an_off_schema_reply_is_retried_and_the_second_wins(sink: RecordingSink) -> None:
    handler = _replies(_reply('{"score": "high"}'), _reply(VALID))
    gateway, _, seen = _gateway(handler)

    result = gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert result == Verdict(score=91)
    assert len(seen) == 2
    assert sink.entries[-1].payload["attempts"] == 2


def test_a_truncated_reply_is_retried_as_a_schema_violation(sink: RecordingSink) -> None:
    gateway, _, seen = _gateway(_replies(_reply('{"sc', "length"), _reply(VALID)))

    assert gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30).score == 91
    assert len(seen) == 2


def test_a_prose_reply_is_retried_as_a_schema_violation(sink: RecordingSink) -> None:
    prose = _reply(f"Sure! Here is the score: {VALID}", "stop")
    gateway, cloud, seen = _gateway(_replies(prose, _reply(VALID)))

    assert gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30) == Verdict(score=91)
    assert len(seen) == 2
    assert cloud.requests_sent == 0
    [audit] = sink.entries
    assert audit.event == COMPLETED_EVENT
    assert audit.payload["attempts"] == 2


def test_a_model_that_is_not_loaded_never_reaches_the_cloud(sink: RecordingSink) -> None:
    not_loaded = httpx.Response(
        404,
        json={
            "error": {
                "message": 'Model "qwen/qwen3-14b" not found. Load it first.',
                "type": "invalid_request_error",
            }
        },
    )
    gateway, cloud, seen = _gateway(lambda _: not_loaded)

    with pytest.raises(LlmUnavailable, match="in LM Studio") as caught:
        gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert not caught.value.transient
    assert len(seen) == 1  # not retried
    assert cloud.requests_sent == 0
    assert sink.entries[-1].status == "unavailable"
    assert sink.entries[-1].payload["fallback_used"] is False


def test_a_server_that_is_down_is_retried_then_falls_back(sink: RecordingSink) -> None:
    gateway, cloud, seen = _gateway(_refused)
    judge = JUDGE_ROW

    result = gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert result == Verdict(score=91)
    assert len(seen) == 1 + judge.max_retries
    assert cloud.rows == ["JUDGE_CLOUD"]
    assert sink.entries[-1].payload["fallback_used"] is True


def test_a_server_that_is_down_without_fallback_raises_transient(sink: RecordingSink) -> None:
    gateway, cloud, seen = _gateway(_refused)

    with pytest.raises(LlmUnavailable) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert caught.value.transient
    assert len(seen) == 1 + ROW.max_retries
    assert cloud.requests_sent == 0


def test_a_garbage_body_is_final_and_names_the_url_setting(sink: RecordingSink) -> None:
    gateway, cloud, seen = _gateway(lambda _: httpx.Response(200, text="<html>hello</html>"))

    with pytest.raises(LlmUnavailable, match="LMSTUDIO_BASE_URL") as caught:
        gateway.complete(LlmRole.JUDGE, MESSAGES, Verdict, timeout_s=30)

    assert not caught.value.transient
    assert len(seen) == 1
    assert cloud.requests_sent == 0


def test_no_prompt_text_reaches_an_error_or_the_audit(sink: RecordingSink) -> None:
    echo = httpx.Response(500, json={"error": {"message": SECRET_PROMPT}})
    gateway, _, _ = _gateway(lambda _: echo)

    with pytest.raises(LlmUnavailable) as caught:
        gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, timeout_s=30)

    assert SECRET_PROMPT not in str(caught.value)
    assert all(SECRET_PROMPT not in entry.model_dump_json() for entry in sink.entries)
