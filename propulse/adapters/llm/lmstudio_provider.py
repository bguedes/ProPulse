"""The LM Studio provider: its OpenAI-compatible chat endpoint, with a strict JSON Schema.

One ``POST {LMSTUDIO_BASE_URL}/v1/chat/completions`` per attempt, over ``httpx`` (never the
``openai`` package), on the base URL's scheme, host and port only, as the first-run probe does.
The request carries the row's model, the messages as given, the pinned ``temperature`` and
``seed``, and ``response_format`` of type ``json_schema`` (strict): a strict-compatible copy of
the caller's schema (:mod:`propulse.adapters.llm.strict_schema`). The reply's
``choices[0].message.content`` is returned for the gateway to validate against the original
model, with any ``null`` sent for a defaulted field removed first; its ``prompt_tokens`` and
``completion_tokens`` go to ``on_usage`` before that, for the ledger's zero-cost entry. Local
calls are never counted before they are sent.

Errors: a refused or timed-out connection, 429 and 5xx are a transient
:class:`LlmUnavailable`; a 404 or 400 whose body is an LM Studio error naming an unknown model
is a non-transient one naming the remedy (load the model in LM Studio, or edit
``models.toml``); any other 404 says ``LMSTUDIO_BASE_URL`` may point at another server; any
other 4xx, a bad URL, or a body that is not a chat completion is non-transient too, and the
gateway never reroutes a
non-transient failure to the cloud. A reply cut off at its length limit, or with no content, is
a :class:`LlmSchemaViolation`. No response body or prompt text ever reaches an error message.
"""

import json
import re
from collections.abc import Callable, Sequence
from typing import Final

import httpx
from pydantic import BaseModel, ConfigDict, NonNegativeInt, ValidationError

from propulse.adapters.llm.probe import probe_origin
from propulse.adapters.llm.strict_schema import drop_defaulted_nulls, schema_name, strict_schema
from propulse.config.models import ModelRow
from propulse.config.settings import LMSTUDIO_BASE_URL_VAR
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage
from propulse.ports.errors import LlmSchemaViolation, LlmUnavailable

CHAT_PATH: Final = "/v1/chat/completions"
HTTP_OK: Final = 200
HTTP_BAD_REQUEST: Final = 400
HTTP_NOT_FOUND: Final = 404
HTTP_TOO_MANY_REQUESTS: Final = 429
HTTP_SERVER_ERROR: Final = 500
TRUNCATED: Final = "length"
MAX_PORT: Final = 65535
HOST_PATTERN: Final = re.compile(r"[A-Za-z0-9._:-]+")
UNKNOWN_MODEL_CODES: Final = frozenset({"model_not_found"})
UNKNOWN_MODEL_PHRASES: Final = (
    "not found",
    "invalid model",
    "not loaded",
    "no models loaded",
    "unknown model",
    "does not exist",
)


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str | None = None


class _Choice(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: _Message
    finish_reason: str | None = None


class _Usage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None


class _Completion(BaseModel):
    """The part of an OpenAI-style chat completion this provider reads."""

    model_config = ConfigDict(extra="ignore")

    choices: list[_Choice]
    usage: _Usage | None = None


def response_format(schema: type[BaseModel]) -> dict[str, object]:
    """The ``response_format`` that constrains the reply to ``schema``'s JSON Schema."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": schema_name(schema),
            "strict": True,
            "schema": strict_schema(schema.model_json_schema()),
        },
    }


def _origin(base_url: str) -> httpx.URL | None:
    """The base URL's scheme, host and port; ``None`` when a request to it could never work."""
    origin = probe_origin(base_url)
    if origin is None or HOST_PATTERN.fullmatch(origin.host) is None:
        return None
    if origin.port is not None and not 0 < origin.port <= MAX_PORT:
        return None
    return origin


def _names_unknown_model(response: httpx.Response) -> bool:
    """Whether the body is an LM Studio error naming an unknown model; read, never rendered."""
    try:
        body = json.loads(response.content)
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str) and code in UNKNOWN_MODEL_CODES:
            return True
        text = error.get("message")
    else:
        text = error
    if not isinstance(text, str):
        return False
    lowered = text.lower()
    return "model" in lowered and any(phrase in lowered for phrase in UNKNOWN_MODEL_PHRASES)


def _status_error(where: str, row: ModelRow, response: httpx.Response) -> LlmUnavailable:
    status = response.status_code
    message = f"{where} answered HTTP {status}"
    if status in (HTTP_NOT_FOUND, HTTP_BAD_REQUEST) and _names_unknown_model(response):
        return LlmUnavailable(
            f"{message}: load {row.model} in LM Studio, or edit models.toml to the identifier "
            "LM Studio shows for a loaded model"
        )
    if status == HTTP_NOT_FOUND:
        return LlmUnavailable(
            f"{message}: {LMSTUDIO_BASE_URL_VAR} may point at another server; check that it "
            "points at LM Studio's local server"
        )
    transient = status == HTTP_TOO_MANY_REQUESTS or status >= HTTP_SERVER_ERROR
    return LlmUnavailable(message, transient=transient)


def _not_lmstudio(where: str, reason: str) -> LlmUnavailable:
    return LlmUnavailable(
        f"{where} at {LMSTUDIO_BASE_URL_VAR} could not be used ({reason}): check that it points "
        "at LM Studio's local server"
    )


class LmStudioProvider:
    """Calls one LM Studio server; a fresh client per call carries that call's timeout."""

    enabled: Final = True

    def __init__(self, base_url: str, *, transport: httpx.BaseTransport | None = None) -> None:
        """Point the provider at a server.

        Args:
            base_url: The server, for example ``http://host.docker.internal:1234``; only its
                scheme, host and port are used.
            transport: The HTTP transport; the network by default, a fake in tests.
        """
        self._base_url = base_url
        self._transport = transport
        self.requests_sent = 0

    @property
    def base_url(self) -> str:
        """The server this provider calls."""
        return self._base_url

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
        raise LlmUnavailable(f"lmstudio model {row.model} is local: its tokens are not counted")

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
            messages: The conversation, sent with its roles as given.
            schema: The expected output; its JSON Schema is sent as a strict
                ``response_format``.
            timeout_s: The most this attempt may take, in seconds.
            on_usage: Receives the reply's token counts, before the reply is checked; ``None``
                when the reply reported none.

        Returns:
            The reply's JSON text, not yet validated.

        Raises:
            LlmUnavailable: The server did not answer, refused the request, or is not usable.
            LlmSchemaViolation: The reply is empty or was cut off.
        """
        where = f"lmstudio model {row.model}"
        origin = _origin(self._base_url)
        if origin is None:
            raise _not_lmstudio(where, "not a usable http or https URL")
        body = {
            "model": row.model,
            "messages": [message.model_dump() for message in messages],
            "temperature": row.temperature,
            "seed": row.seed,
            "response_format": response_format(schema),
            "stream": False,
        }
        try:
            with httpx.Client(
                transport=self._transport, timeout=timeout_s, follow_redirects=False
            ) as client:
                self.requests_sent += 1
                response = client.post(origin.copy_with(path=CHAT_PATH), json=body)
        except httpx.TransportError as err:  # refused, reset, timed out
            raise LlmUnavailable(
                f"{where} could not be reached ({type(err).__name__})", transient=True
            ) from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as err:
            raise _not_lmstudio(where, type(err).__name__) from None
        if response.status_code != HTTP_OK:
            raise _status_error(where, row, response)
        content = self._content(where, response, on_usage)
        try:
            reply = json.loads(content)
        except ValueError:
            return content  # the gateway reports it as a schema violation
        return json.dumps(
            drop_defaulted_nulls(reply, schema.model_json_schema()), ensure_ascii=False
        )

    @staticmethod
    def _content(
        where: str, response: httpx.Response, on_usage: Callable[[TokenUsage | None], None]
    ) -> str:
        """Read the first choice's content, handing the usage over first."""
        try:
            completion = _Completion.model_validate_json(response.content)
        except ValidationError:  # its text could echo the body: never chained or rendered
            raise _not_lmstudio(where, "the reply is not a chat completion") from None
        usage = completion.usage
        on_usage(
            None
            if usage is None
            else TokenUsage(
                input_tokens=usage.prompt_tokens or 0, output_tokens=usage.completion_tokens or 0
            )
        )
        if not completion.choices:
            raise _not_lmstudio(where, "the reply has no choices")
        choice = completion.choices[0]
        if choice.finish_reason == TRUNCATED:
            raise LlmSchemaViolation(f"{where} stopped at its length limit")
        if not choice.message.content:
            raise LlmSchemaViolation(f"{where} returned no content")
        return choice.message.content
