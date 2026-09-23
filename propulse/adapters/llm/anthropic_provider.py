"""The cloud provider: Anthropic structured outputs (``output_config.format``, json_schema).

The key comes from the keychain through the companion, as ``PROPULSE_ANTHROPIC_API_KEY``.
Without it the provider is disabled: every call raises :class:`LlmUnavailable` and nothing is
sent. The conversation must open with its ``system`` turns and end with a ``user`` turn,
or :class:`InvalidConversation` is raised before any request. No sampling parameter is ever
sent, since current Claude models reject them. The SDK's own retries are off; the gateway
owns retrying. Errors are mapped most specific first: a
refusal, a truncation, then connection errors, 429 and 5xx (transient), then any other 4xx.
"""

from collections.abc import Sequence
from typing import Final

import anthropic
import httpx2
from anthropic.types import MessageParam
from pydantic import BaseModel

from propulse.adapters.llm.conversation import check_conversation
from propulse.config.models import ModelRow
from propulse.domain.llm import ChatMessage
from propulse.ports.errors import LlmRefused, LlmSchemaViolation, LlmUnavailable

MAX_TOKENS: Final = 16000
NO_KEY: Final = "no Anthropic API key in the keychain"
HTTP_TOO_MANY_REQUESTS: Final = 429
HTTP_SERVER_ERROR: Final = 500
REFUSAL: Final = "refusal"
TRUNCATED: Final = "max_tokens"
TEXT_BLOCK: Final = "text"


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
            http_client: The HTTP client; the SDK's default by default, a fake transport in
                tests.
            base_url: The API origin; the SDK's default by default.
        """
        key = (api_key or "").strip()
        self._client = (
            anthropic.Anthropic(
                api_key=key, max_retries=0, http_client=http_client, base_url=base_url
            )
            if key
            else None
        )
        self.requests_sent = 0

    @property
    def enabled(self) -> bool:
        """Whether a key was given."""
        return self._client is not None

    def close(self) -> None:
        """Release the HTTP connections, if any."""
        if self._client is not None:
            self._client.close()

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> str:
        """Ask the row's model for JSON matching ``schema``.

        Args:
            row: The configured row: model and effort.
            messages: The conversation; ``system`` turns become the system prompt.
            schema: The expected output, sent as a json_schema output format.
            timeout_s: The most this attempt may take, in seconds.

        Returns:
            The first text block, not yet validated.

        Raises:
            LlmUnavailable: No key, or the API could not be reached or refused the request.
            LlmRefused: The model refused.
            LlmSchemaViolation: The reply was cut off or has no text block.
            InvalidConversation: The turns are out of order; nothing was sent.
        """
        if self._client is None:
            raise LlmUnavailable(NO_KEY)
        check_conversation(messages)
        where = f"anthropic model {row.model}"
        try:
            output_schema = anthropic.transform_schema(schema)
        except Exception as err:  # the SDK rejects the schema: nothing can be sent
            raise LlmUnavailable(
                f"{schema.__name__} cannot be sent as a structured output schema "
                f"({type(err).__name__})"
            ) from None
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        turns: list[MessageParam] = [
            {"role": m.role, "content": m.content} for m in messages if m.role != "system"
        ]
        self.requests_sent += 1
        try:
            reply = self._client.messages.create(
                model=row.model,
                max_tokens=MAX_TOKENS,
                messages=turns,
                system=system or anthropic.omit,
                output_config={
                    "format": {
                        "type": "json_schema",
                        "schema": output_schema,
                    },
                    "effort": row.effort,
                },
                timeout=timeout_s,
            )
        except anthropic.APIConnectionError as err:  # timeouts included
            raise LlmUnavailable(
                f"{where} could not be reached ({type(err).__name__})", transient=True
            ) from None
        except anthropic.APIStatusError as err:
            transient = (
                err.status_code == HTTP_TOO_MANY_REQUESTS or err.status_code >= HTTP_SERVER_ERROR
            )
            raise LlmUnavailable(
                f"{where} answered HTTP {err.status_code}", transient=transient
            ) from None
        except anthropic.AnthropicError as err:
            raise LlmUnavailable(f"{where} failed ({type(err).__name__})") from None
        if reply.stop_reason == REFUSAL:
            raise LlmRefused(f"{where} refused")
        if reply.stop_reason == TRUNCATED:
            raise LlmSchemaViolation(f"{where} stopped at max_tokens")
        for block in reply.content:
            if block.type == TEXT_BLOCK:
                return block.text
        raise LlmSchemaViolation(f"{where} returned no text block")
