"""The egress contract (AD-5, ADR-0009): hosted hosts are Anthropic plus the declared endpoints.

A gateway is built with every endpoint the shipped ``providers.toml`` shows as an example,
declared, and with an Anthropic key. The set of hosts its hosted providers can reach must equal
``{"api.anthropic.com"}`` plus the declared ``base_url`` hosts, every one over HTTPS, and every
request a hosted provider sends, recorded through a mock transport, must be a ``POST`` to one of
them. A proxy set in the environment is ignored: the requests still reach only the declared
hosts. No network is used.
"""

import json
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

import httpx
import httpx2
import pytest
from pydantic import BaseModel

from propulse.adapters.llm import build_gateway
from propulse.config.models import ModelConfig, load_model_config
from propulse.config.pricing import load_pricing
from propulse.config.providers import DEFAULT_PROVIDERS_PATH, EndpointConfig, load_endpoints
from propulse.config.settings import Settings
from propulse.domain.llm import ChatMessage, Provider
from tests.unit.adapters.llm.support import InMemoryLedger, ignore_usage

ANTHROPIC_HOST = "api.anthropic.com"
PROXY = "http://proxy.invalid:9"
MESSAGES = (
    ChatMessage(role="system", content="Score it."),
    ChatMessage(role="user", content="An offer"),
)
VALID = json.dumps({"score": 1})


class Verdict(BaseModel):
    score: int


def _declared_examples(tmp_path: Path) -> EndpointConfig:
    """Every commented example of the shipped ``providers.toml``, declared."""
    text = DEFAULT_PROVIDERS_PATH.read_text(encoding="utf-8")
    examples = text[text.index("# [endpoints.") :]
    path = tmp_path / "providers.toml"
    path.write_text(
        "\n".join(line.removeprefix("# ") for line in examples.splitlines()), encoding="utf-8"
    )
    return load_endpoints(path)


def _chat(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": VALID}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )


def _anthropic(request: httpx2.Request) -> httpx2.Response:
    if request.url.path.endswith("/count_tokens"):
        return httpx2.Response(200, json={"input_tokens": 1})
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5",
            "content": [{"type": "text", "text": VALID}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


@pytest.fixture
def declared(tmp_path: Path) -> EndpointConfig:
    endpoints = _declared_examples(tmp_path)
    assert len(endpoints.endpoints) >= 2  # the contract is not vacuous
    return endpoints


def test_the_hosted_hosts_are_anthropic_plus_the_declared_endpoints_over_https_and_post(
    declared: EndpointConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROPULSE_ANTHROPIC_API_KEY", "sk-ant-egress")
    for variable in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):  # never honoured: trust_env off
        monkeypatch.setenv(variable, PROXY)
    trusts: list[bool] = []

    class RecordingClient(httpx.Client):
        """An ``httpx.Client`` that records whether it trusts the environment."""

        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - httpx.Client's own kwargs
            trusts.append(kwargs.get("trust_env", True))
            super().__init__(**kwargs)

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    endpoint_seen: list[httpx.Request] = []
    cloud_seen: list[httpx2.Request] = []

    def endpoint_handler(request: httpx.Request) -> httpx.Response:
        endpoint_seen.append(request)
        return _chat(request)

    def cloud_handler(request: httpx2.Request) -> httpx2.Response:
        cloud_seen.append(request)
        return _anthropic(request)

    shipped = load_model_config()
    config = ModelConfig(rows=shipped.rows, endpoints=declared.endpoints)
    keys = {endpoint.key_variable: "sk-egress" for endpoint in declared.endpoints.values()}
    gateway = build_gateway(
        Settings(),
        config,
        ledger=InMemoryLedger(),
        pricing=load_pricing(),
        endpoint_transport=httpx.MockTransport(endpoint_handler),
        anthropic_http_client=httpx2.Client(transport=httpx2.MockTransport(cloud_handler)),
        environ=MappingProxyType(keys),
    )

    hosts = gateway.hosted_hosts()
    declared_hosts = {urlsplit(e.base_url).hostname for e in declared.endpoints.values()}
    assert hosts == {ANTHROPIC_HOST} | declared_hosts
    assert all(urlsplit(e.base_url).scheme == "https" for e in declared.endpoints.values())

    judge_cloud = shipped.rows["JUDGE_CLOUD"]
    cloud = gateway.provider(Provider.ANTHROPIC)
    cloud.count_tokens(judge_cloud, MESSAGES, Verdict, 5)
    cloud.complete(judge_cloud, MESSAGES, Verdict, 5, on_usage=ignore_usage)
    for name, endpoint in declared.endpoints.items():
        row = judge_cloud.model_copy(
            update={"provider": Provider.OPENAI_COMPATIBLE, "endpoint": name, "effort": None}
        )
        client = gateway.endpoint(name)
        client.count_tokens(row, MESSAGES, Verdict, 5)
        assert client.complete(row, MESSAGES, Verdict, 5, on_usage=ignore_usage) == VALID
        assert endpoint.host in hosts

    assert len(endpoint_seen) == len(declared.endpoints)  # counting an endpoint sends nothing
    assert {r.method for r in endpoint_seen} | {r.method for r in cloud_seen} == {"POST"}
    assert {r.url.scheme for r in endpoint_seen} | {r.url.scheme for r in cloud_seen} == {"https"}
    assert {r.url.host for r in endpoint_seen} == declared_hosts
    assert trusts == [False] * len(declared.endpoints)  # no env proxy or .netrc, ever
    assert {r.url.host for r in cloud_seen} == {ANTHROPIC_HOST}
    gateway.close()


def test_with_nothing_declared_the_only_hosted_host_is_anthropic() -> None:
    gateway = build_gateway(Settings(), ledger=InMemoryLedger(), environ={})

    assert gateway.hosted_hosts() == {ANTHROPIC_HOST}
    gateway.close()
