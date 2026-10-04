"""The hosted OpenAI-compatible provider: one endpoint declared in ``providers.toml`` (ADR-0009).

One ``POST {base_url}/chat/completions`` per attempt, over ``httpx`` (never the ``openai``
package or any vendor SDK), with ``Authorization: Bearer <key>`` and redirects never followed.
The body carries the row's model and messages, the endpoint's max-tokens field set to the row's
``max_output_tokens``, the ``response_format``, the row's effort in the endpoint's reasoning
style, ``temperature`` and ``seed`` only when the row sets them, and ``stream: false``.

- ``strict_schema`` mode sends a strict ``json_schema`` response format.
- ``json_object`` mode sends ``{"type": "json_object"}`` and appends the schema to the system
  message. The reply is validated by the gateway exactly as a strict reply is: a mismatch is a
  schema violation, retried, then failed.

The key is read from ``PROPULSE_LLM_KEY_<ENDPOINT>`` by the composition root. Without it the
provider is disabled: the gateway skips it as a fallback, and as a role's own row every call
raises a non-transient :class:`LlmUnavailable` naming the variable, before anything is sent.
The key never appears in an error, a log line or an audit entry.

:meth:`OpenAICompatibleProvider.count_tokens` is the deliberate overestimate of AD-4: the
serialized request body's UTF-8 bytes divided by three, rounded up (the gateway's projection
adds 5 % and the whole output allowance). It overestimates typical prose (about four bytes per
token); it is not a strict bound. Usage comes from ``usage.prompt_tokens`` and
``usage.completion_tokens``; a reply without usage reports ``None``, so the projection is
recorded, flagged ``estimated``.

Errors: a transport error (refused, reset, timed out), 429 and 5xx are a transient
:class:`LlmUnavailable`; any other status is non-transient and names the endpoint and status
only. A request that may have been processed without usage coming back (a 5xx, a reply that
could not be decoded, or a transport error after the request left) reports ``None`` to
``on_usage``. Proxies and ``.netrc`` from the environment are never used. A refusal or a
content-filter stop is a :class:`LlmRefused`, never retried or rerouted. A reply cut off at its
length limit, or with no content, is a :class:`LlmSchemaViolation`.
"""

import json
import math
from collections.abc import Callable, Sequence
from typing import Final

import httpx
from pydantic import BaseModel

from propulse.adapters.llm.openai_chat import (
    HTTP_OK,
    HTTP_SERVER_ERROR,
    JSON_OBJECT_FORMAT,
    effort_fields,
    is_transient,
    read_content,
    response_format,
    with_schema_instruction,
    without_defaulted_nulls,
)
from propulse.config.models import ModelRow
from propulse.config.providers import Endpoint
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage
from propulse.ports.errors import LlmUnavailable

BYTES_PER_TOKEN: Final = 3
"""The byte estimate's divisor: a deliberate overestimate, not a strict bound.

Typical prose runs near four bytes per token, so dividing by three overcounts it. Text that
tokenizes densely (a digit or a symbol per token) can still exceed the estimate.
"""
NOT_SENT: Final = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.UnsupportedProtocol,
)
"""Transport errors raised before the request left: nothing can have been billed."""
AUTH_REFUSED: Final = frozenset({401, 403})
KEY_REMEDY: Final = (
    "the key in {variable} was refused: set it again with "
    "`uv run python -m companion key set {name}`, then restart ProPulse"
)


def byte_estimate(body: object) -> int:
    """The gateway's input-token estimate of ``body``: its UTF-8 bytes / 3, rounded up.

    ``body`` is serialised exactly as ``httpx`` sends ``json=``: compact separators, no ASCII
    escaping, no NaN.
    """
    serialized = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return math.ceil(len(serialized.encode("utf-8")) / BYTES_PER_TOKEN)


def request_body(
    endpoint: Endpoint, row: ModelRow, messages: Sequence[ChatMessage], schema: type[BaseModel]
) -> dict[str, object]:
    """The JSON body sent to ``endpoint`` for ``row``; story 4.6 sizes it without a key."""
    strict = endpoint.structured_mode == "strict_schema"
    sampling = {
        key: value
        for key, value in (("temperature", row.temperature), ("seed", row.seed))
        if value is not None
    }
    return {
        "model": row.model,
        "messages": (
            [message.model_dump() for message in messages]
            if strict
            else with_schema_instruction(messages, schema)
        ),
        endpoint.max_tokens_field: row.max_output_tokens,
        "response_format": response_format(schema) if strict else dict(JSON_OBJECT_FORMAT),
        **effort_fields(endpoint.reasoning_style, row.effort),
        **sampling,
        "stream": False,
    }


class OpenAICompatibleProvider:
    """Calls one declared endpoint; a fresh client per call carries that call's timeout."""

    def __init__(
        self,
        endpoint: Endpoint,
        api_key: str | None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Point the provider at ``endpoint``.

        Args:
            endpoint: The validated ``providers.toml`` entry.
            api_key: Its key, or ``None`` (or blank) to disable the provider.
            transport: The HTTP transport; the network by default, a fake in tests.
        """
        self._endpoint = endpoint
        self._key = (api_key or "").strip() or None
        self._transport = transport
        self.requests_sent = 0

    @property
    def enabled(self) -> bool:
        """Whether a key was given."""
        return self._key is not None

    @property
    def endpoint(self) -> Endpoint:
        """The endpoint this provider calls."""
        return self._endpoint

    @property
    def host(self) -> str:
        """The one host every request goes to."""
        return self._endpoint.host

    def _where(self, row: ModelRow) -> str:
        return f"openai_compatible endpoint {self._endpoint.name} model {row.model}"

    def _require_key(self, row: ModelRow) -> str:
        if self._key is None:
            raise LlmUnavailable(
                f"{self._where(row)}: no API key in {self._endpoint.key_variable}, so nothing "
                "was sent"
            )
        return self._key

    def body(
        self, row: ModelRow, messages: Sequence[ChatMessage], schema: type[BaseModel]
    ) -> dict[str, object]:
        """The JSON body :meth:`complete` sends for ``row``."""
        return request_body(self._endpoint, row, messages, schema)

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        """Estimate the input tokens: the sent body's UTF-8 bytes / 3, rounded up.

        The body is serialised exactly as ``httpx`` sends ``json=``: compact separators, no
        ASCII escaping, no NaN.

        Raises:
            LlmUnavailable: No key (not transient); nothing is sent.
        """
        self._require_key(row)
        return byte_estimate(self.body(row, messages, schema))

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
            row: The configured row: model, effort, output allowance, optional sampling.
            messages: The conversation, sent with its roles as given (plus the schema in the
                system message in ``json_object`` mode).
            schema: The expected output.
            timeout_s: The most this attempt may take, in seconds.
            on_usage: Receives the reply's token counts before the reply is checked; ``None``
                when a request was sent but no usage came back.

        Returns:
            The reply's JSON text, not yet validated.

        Raises:
            LlmUnavailable: No key, the endpoint could not be reached, or it refused.
            LlmSchemaViolation: The reply is empty or was cut off.
        """
        key = self._require_key(row)
        where = self._where(row)
        body = self.body(row, messages, schema)
        headers = {"Authorization": f"Bearer {key}"}
        try:
            with httpx.Client(
                transport=self._transport,
                timeout=timeout_s,
                follow_redirects=False,
                trust_env=False,  # no proxy or .netrc from the environment: only the endpoint
            ) as client:
                self.requests_sent += 1
                response = client.post(self._endpoint.chat_url, json=body, headers=headers)
        except httpx.TransportError as err:  # refused, reset, timed out
            if not isinstance(err, NOT_SENT):
                on_usage(None)  # it was sent: it may have been billed
            raise LlmUnavailable(
                f"{where} could not be reached ({type(err).__name__})", transient=True
            ) from None
        except httpx.DecodingError:  # sent and answered, but the body could not be decoded
            on_usage(None)
            raise LlmUnavailable(f"{where} sent a reply that could not be decoded") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as err:
            raise self._unusable(where, type(err).__name__) from None
        if response.status_code != HTTP_OK:
            status = response.status_code
            if status >= HTTP_SERVER_ERROR:
                on_usage(None)  # it may have been processed and billed
            raise LlmUnavailable(
                self._status_message(where, status), transient=is_transient(status)
            )
        content = read_content(
            where, response, on_usage, lambda reason: self._unusable(where, reason)
        )
        return without_defaulted_nulls(content, schema)

    def _status_message(self, where: str, status: int) -> str:
        """``answered HTTP N``; a 401 or 403 adds where the key is set, never the key."""
        message = f"{where} answered HTTP {status}"
        if status not in AUTH_REFUSED:
            return message
        remedy = KEY_REMEDY.format(variable=self._endpoint.key_variable, name=self._endpoint.name)
        return f"{message}: {remedy}"

    def _unusable(self, where: str, reason: str) -> LlmUnavailable:
        return LlmUnavailable(
            f"{where} could not be used ({reason}): check base_url in providers.toml"
        )
