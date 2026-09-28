"""The cloud provider: Anthropic structured outputs (``output_config.format``, json_schema).

The key comes from the keychain through the companion, as ``PROPULSE_ANTHROPIC_API_KEY``.
Without it the provider is disabled: every call raises :class:`LlmUnavailable` and nothing is
sent. The conversation must open with its ``system`` turns and end with a ``user`` turn,
or :class:`InvalidConversation` is raised before any request. No sampling parameter is ever
sent, since current Claude models reject them. The SDK's own retries are off; the gateway
owns retrying. Errors are mapped most specific first: a
refusal, a truncation, then connection errors, 429 and 5xx (transient), then any other 4xx.

:meth:`AnthropicProvider.count_tokens` counts the input of exactly the request
:meth:`AnthropicProvider.complete` would send (model, system, messages and output format), for
the gateway's cost projection. ``max_tokens`` is the row's ``max_output_tokens``. Every
response's usage (input, output with thinking, cache read and cache creation tokens) is handed
to ``on_usage`` before the reply is checked, so a refusal or a truncation is metered too. A
request that may have reached the API but brought back no usage (a timeout or a dropped
connection after connecting, a 5xx) reports ``None``, so the gateway records its projection;
one that never connected, a 429 or another 4xx is not billed and reports nothing.

The default HTTP client ignores the environment (``trust_env=False``): no proxy variable or
``.netrc`` can carry a request anywhere but the API host. The SDK's own default client mounts
the environment's proxies whatever ``trust_env`` says, so it is never used.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import urlsplit

import anthropic
import httpx2
from anthropic.types import MessageParam, OutputConfigParam, Usage
from pydantic import BaseModel

from propulse.adapters.llm.conversation import check_conversation
from propulse.config.models import ModelRow
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage
from propulse.ports.errors import LlmRefused, LlmSchemaViolation, LlmUnavailable

NO_KEY: Final = "no Anthropic API key in the keychain"
DEFAULT_HOST: Final = "api.anthropic.com"
HTTP_TOO_MANY_REQUESTS: Final = 429
HTTP_SERVER_ERROR: Final = 500
REFUSAL: Final = "refusal"
TRUNCATED: Final = "max_tokens"
TEXT_BLOCK: Final = "text"


def default_http_client() -> httpx2.Client:
    """The SDK's timeout, limits and redirects, without trusting the environment.

    Closed with the provider, since the SDK client closes its HTTP client.
    """
    return httpx2.Client(
        trust_env=False,  # no proxy or .netrc from the environment: only the API host
        timeout=anthropic.DEFAULT_TIMEOUT,
        limits=anthropic.DEFAULT_CONNECTION_LIMITS,
        follow_redirects=True,
    )


class AnthropicProvider:
    """Calls the Anthropic Messages API, or refuses every call when there is no key."""

    def __init__(
        self,
        api_key: str | None,
        *,
        http_client: httpx2.Client | None = None,
        base_url: str | None = None,
    ) -> None:
        """Build the client, or the disabled provider when ``api_key`` is ``None`` or blank.

        Args:
            api_key: The Anthropic API key, or ``None``.
            http_client: The HTTP client; :func:`default_http_client` by default (built only
                with a key), a fake transport in tests.
            base_url: The API origin; the SDK's default by default.
        """
        key = (api_key or "").strip()
        self._client = (
            anthropic.Anthropic(
                api_key=key,
                max_retries=0,
                http_client=http_client or default_http_client(),
                base_url=base_url,
            )
            if key
            else None
        )
        self._host = (urlsplit(base_url).hostname if base_url else None) or DEFAULT_HOST
        self.requests_sent = 0

    @property
    def host(self) -> str:
        """The API host every request goes to: ``api.anthropic.com`` by default."""
        return self._host

    @property
    def enabled(self) -> bool:
        """Whether a key was given."""
        return self._client is not None

    def close(self) -> None:
        """Release the HTTP connections, if any."""
        if self._client is not None:
            self._client.close()

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        """Count the input tokens of the request :meth:`complete` would send; nothing is generated.

        Args:
            row: The configured row: model and effort.
            messages: The conversation.
            schema: The expected output, counted as the json_schema output format.
            timeout_s: The most the count may take, in seconds.

        Returns:
            The input tokens.

        Raises:
            LlmUnavailable: No key, or the count failed.
            InvalidConversation: The turns are out of order; nothing was sent.
        """
        client = self._require_client()
        request = _request(row, messages, schema)
        where = f"anthropic model {row.model}"
        try:
            counted = client.messages.count_tokens(
                model=request.model,
                messages=request.messages,
                system=request.system,
                output_config=request.output_config,
                timeout=timeout_s,
            )
        except anthropic.AnthropicError as err:
            raise _api_error(where, err) from None
        return counted.input_tokens

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        """Ask the row's model for JSON matching ``schema``.

        Args:
            row: The configured row: model, effort and ``max_output_tokens``.
            messages: The conversation; ``system`` turns become the system prompt.
            schema: The expected output, sent as a json_schema output format.
            timeout_s: The most this attempt may take, in seconds.
            on_usage: Receives the response's usage, before the reply is checked; ``None``
                when the request may have been billed but no usage came back.

        Returns:
            The first text block, not yet validated.

        Raises:
            LlmUnavailable: No key, or the API could not be reached or refused the request.
            LlmRefused: The model refused.
            LlmSchemaViolation: The reply was cut off or has no text block.
            InvalidConversation: The turns are out of order; nothing was sent.
        """
        client = self._require_client()
        request = _request(row, messages, schema)
        where = f"anthropic model {row.model}"
        self.requests_sent += 1
        try:
            reply = client.messages.create(
                model=request.model,
                max_tokens=row.max_output_tokens,
                messages=request.messages,
                system=request.system,
                output_config=request.output_config,
                timeout=timeout_s,
            )
        except anthropic.AnthropicError as err:
            if _may_be_billed(err):
                on_usage(None)
            raise _api_error(where, err) from None
        on_usage(_usage(reply.usage))
        if reply.stop_reason == REFUSAL:
            raise LlmRefused(f"{where} refused")
        if reply.stop_reason == TRUNCATED:
            raise LlmSchemaViolation(f"{where} stopped at max_tokens")
        for block in reply.content:
            if block.type == TEXT_BLOCK:
                return block.text
        raise LlmSchemaViolation(f"{where} returned no text block")

    def _require_client(self) -> anthropic.Anthropic:
        if self._client is None:
            raise LlmUnavailable(NO_KEY)
        return self._client


@dataclass(frozen=True)
class _Request:
    """What the count and the request share: model, system, turns and output format."""

    model: str
    system: str | anthropic.Omit
    messages: list[MessageParam]
    output_config: OutputConfigParam


def _request(row: ModelRow, messages: Sequence[ChatMessage], schema: type[BaseModel]) -> _Request:
    """Build what the count and the request share.

    Raises:
        InvalidConversation: The turns are out of order.
        LlmUnavailable: The SDK cannot turn ``schema`` into an output format.
    """
    check_conversation(messages)
    try:
        output_schema = anthropic.transform_schema(schema)
    except Exception as err:  # the SDK rejects the schema: nothing can be sent
        raise LlmUnavailable(
            f"{schema.__name__} cannot be sent as a structured output schema ({type(err).__name__})"
        ) from None
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    turns: list[MessageParam] = [
        {"role": m.role, "content": m.content} for m in messages if m.role != "system"
    ]
    return _Request(
        model=row.model,
        system=system or anthropic.omit,
        messages=turns,
        output_config={
            "format": {"type": "json_schema", "schema": output_schema},
            "effort": _effort(row),
        },
    )


def _effort(row: ModelRow) -> Literal["low", "medium", "high"]:
    """The row's effort; boot guarantees an anthropic row has one of the three."""
    effort = row.effort
    if effort == "low" or effort == "medium" or effort == "high":
        return effort
    raise LlmUnavailable(f"anthropic model {row.model}: effort {effort!r} cannot be sent")


def _api_error(where: str, err: anthropic.AnthropicError) -> LlmUnavailable:
    """Map an SDK error: connection errors, 429 and 5xx are transient; the rest are not."""
    if isinstance(err, anthropic.APIConnectionError):  # timeouts included
        return LlmUnavailable(
            f"{where} could not be reached ({type(err).__name__})", transient=True
        )
    if isinstance(err, anthropic.APIStatusError):
        transient = (
            err.status_code == HTTP_TOO_MANY_REQUESTS or err.status_code >= HTTP_SERVER_ERROR
        )
        return LlmUnavailable(f"{where} answered HTTP {err.status_code}", transient=transient)
    return LlmUnavailable(f"{where} failed ({type(err).__name__})")


def _may_be_billed(err: anthropic.AnthropicError) -> bool:
    """Whether a failed request may still have been processed: sent, then no reply or a 5xx.

    A connection that was never opened (connect error or timeout) or never taken from the
    pool (pool timeout) sent nothing.
    """
    if isinstance(err, anthropic.APIConnectionError):
        return not isinstance(
            err.__cause__, httpx2.ConnectError | httpx2.ConnectTimeout | httpx2.PoolTimeout
        )
    return isinstance(err, anthropic.APIStatusError) and err.status_code >= HTTP_SERVER_ERROR


def _usage(usage: Usage) -> TokenUsage:
    """The billed tokens of one response; the cache counts are absent when nothing was cached."""
    return TokenUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_input_tokens or 0,
        cache_write_tokens=usage.cache_creation_input_tokens or 0,
    )
