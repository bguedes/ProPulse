"""The local provider: Ollama on the host, with the output schema passed as ``format``.

Sampling is pinned from the row (``temperature`` and ``seed``), so the same inputs give the
same output. The reply's text is returned as-is for the gateway to validate; nothing here
parses it. The response's ``prompt_eval_count`` and ``eval_count`` are handed to ``on_usage``,
for the ledger's zero-cost entry; local calls are never counted before they are sent. Connection
errors, timeouts, 429, 5xx and in-stream errors become a transient
:class:`LlmUnavailable`; a bad URL, a rejected request or a reply that is not an Ollama chat
response become a non-transient one, which the gateway never reroutes to the cloud.
"""

from collections.abc import Callable, Sequence
from typing import Final

import httpx
import ollama
from pydantic import BaseModel

from propulse.config.models import ModelRow
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage
from propulse.ports.errors import LlmSchemaViolation, LlmUnavailable

HTTP_NOT_FOUND: Final = 404
HTTP_TOO_MANY_REQUESTS: Final = 429
HTTP_SERVER_ERROR: Final = 500
NO_HTTP_STATUS: Final = -1
TRUNCATED: Final = "length"


def _is_transient(status_code: int) -> bool:
    return status_code in (NO_HTTP_STATUS, HTTP_TOO_MANY_REQUESTS) or (
        status_code >= HTTP_SERVER_ERROR
    )


def _response_error(where: str, row: ModelRow, err: ollama.ResponseError) -> LlmUnavailable:
    status = err.status_code
    if status == NO_HTTP_STATUS:
        return LlmUnavailable(f"{where} reported an error while answering", transient=True)
    message = f"{where} answered HTTP {status}"
    if status == HTTP_NOT_FOUND:
        message += f": pull it with `ollama pull {row.model}`, or edit models.toml"
    return LlmUnavailable(message, transient=_is_transient(status))


class OllamaProvider:
    """Calls one Ollama server; a fresh client per call carries that call's timeout."""

    enabled: Final = True

    def __init__(self, base_url: str, *, transport: httpx.BaseTransport | None = None) -> None:
        """Point the provider at a server.

        Args:
            base_url: The server, for example ``http://host.docker.internal:11434``.
            transport: The HTTP transport; the network by default, a fake in tests.
        """
        self._base_url = base_url
        self._transport = transport
        self.requests_sent = 0

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        """Local calls cost nothing and are never counted; the gateway never asks.

        Raises:
            LlmUnavailable: Always.
        """
        raise LlmUnavailable(f"ollama model {row.model} is local: its tokens are not counted")

    @property
    def base_url(self) -> str:
        """The server this provider calls."""
        return self._base_url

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
            row: The configured row: model, pinned temperature and seed.
            messages: The conversation.
            schema: The expected output; its JSON Schema is sent as ``format``.
            timeout_s: The most this attempt may take, in seconds.
            on_usage: Receives the reply's token counts, before the reply is checked.

        Returns:
            The reply's JSON text, not yet validated.

        Raises:
            LlmUnavailable: The server did not answer, refused the request, or is not usable.
            LlmSchemaViolation: The reply is empty or was cut off.
        """
        where = f"ollama model {row.model}"
        client: ollama.Client | None = None
        try:
            client = ollama.Client(
                host=self._base_url,
                timeout=timeout_s,
                transport=self._transport,
                trust_env=False,  # no proxy or .netrc from the environment: only the host
            )
            self.requests_sent += 1
            response = client.chat(
                model=row.model,
                messages=[message.model_dump() for message in messages],
                format=schema.model_json_schema(),
                options={"temperature": row.temperature, "seed": row.seed},
                stream=False,
            )
        except ollama.ResponseError as err:
            raise _response_error(where, row, err) from None
        except (ConnectionError, httpx.TransportError) as err:  # timeouts included
            raise LlmUnavailable(
                f"{where} could not be reached ({type(err).__name__})", transient=True
            ) from None
        except (ollama.RequestError, httpx.InvalidURL, ValueError, TypeError) as err:
            # A bad OLLAMA_BASE_URL, a rejected request, or a 200 that is not a chat response
            # (JSONDecodeError and pydantic's ValidationError are ValueErrors).
            raise LlmUnavailable(
                f"{where} at OLLAMA_BASE_URL could not be used ({type(err).__name__}): check "
                "that it points at Ollama"
            ) from None
        finally:
            if client is not None:
                client.close()  # type: ignore[no-untyped-call]  # ollama 0.6.2 leaves it unannotated
        on_usage(
            TokenUsage(
                input_tokens=response.prompt_eval_count or 0,
                output_tokens=response.eval_count or 0,
            )
        )
        if response.done_reason == TRUNCATED:
            raise LlmSchemaViolation(f"{where} stopped at its length limit")
        content = response.message.content
        if not content:
            raise LlmSchemaViolation(f"{where} returned no content")
        return content
