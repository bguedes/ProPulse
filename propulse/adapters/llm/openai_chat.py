"""What LM Studio and the OpenAI-compatible endpoints share: the chat-completions dialect.

The reply model (only the parts a provider reads), the strict ``response_format``, the
``json_object`` fallback that carries the schema in the system message, the effort per
reasoning style, and reading one completion: its usage handed over first, then its first
choice's content. A reply carrying a ``refusal``, or stopped by the provider's content
filter, is a :class:`LlmRefused`: never retried or rerouted. A reply cut off at its length
limit, or with no content, is a :class:`LlmSchemaViolation`; a body that is not a chat
completion is the caller's :class:`LlmUnavailable`. No response body or prompt text ever
reaches an error message.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Final

import httpx
from pydantic import BaseModel, ConfigDict, NonNegativeInt, ValidationError

from propulse.adapters.llm.strict_schema import drop_defaulted_nulls, schema_name, strict_schema
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import ChatMessage
from propulse.ports.errors import LlmRefused, LlmSchemaViolation, LlmUnavailable

HTTP_OK: Final = 200
HTTP_TOO_MANY_REQUESTS: Final = 429
HTTP_SERVER_ERROR: Final = 500
TRUNCATED: Final = "length"
CONTENT_FILTER: Final = "content_filter"
JSON_OBJECT_FORMAT: Final[Mapping[str, str]] = {"type": "json_object"}
SCHEMA_INSTRUCTION: Final = (
    "Reply with one JSON object only, no prose and no code fence, that validates against this "
    "JSON Schema:\n{schema}"
)
EFFORT_NONE: Final = "none"

type Unusable = Callable[[str], LlmUnavailable]


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore")

    content: str | None = None
    refusal: str | None = None


class _Choice(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: _Message
    finish_reason: str | None = None


class _Usage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None


class _Completion(BaseModel):
    """The part of an OpenAI-style chat completion a provider reads."""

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


def with_schema_instruction(
    messages: Sequence[ChatMessage], schema: type[BaseModel]
) -> list[dict[str, str]]:
    """The messages with ``schema`` appended to the system message (``json_object`` mode).

    The instruction joins the last system turn, or opens the conversation as one when there is
    none, so the rest of the conversation is sent as given.
    """
    instruction = SCHEMA_INSTRUCTION.format(
        schema=json.dumps(schema.model_json_schema(), ensure_ascii=False, sort_keys=True)
    )
    turns = [message.model_dump() for message in messages]
    systems = [index for index, turn in enumerate(turns) if turn["role"] == "system"]
    if not systems:
        return [{"role": "system", "content": instruction}, *turns]
    last = systems[-1]
    turns[last] = {**turns[last], "content": f"{turns[last]['content']}\n\n{instruction}"}
    return turns


def effort_fields(style: str, effort: str | None) -> dict[str, object]:
    """The body fields carrying ``effort`` in ``style``; none when no effort is set.

    Boot has already refused an effort the style cannot express.
    """
    if effort is None or style == "none":
        return {}
    if style == "reasoning_effort":
        return {"reasoning_effort": effort}
    if style == "enable_thinking":
        return {"enable_thinking": effort != EFFORT_NONE}
    if style == "thinking":
        return {"thinking": {"type": "disabled" if effort == EFFORT_NONE else "enabled"}}
    return {}


def is_transient(status: int) -> bool:
    """429 and 5xx may pass on a retry; any other failing status will not."""
    return status == HTTP_TOO_MANY_REQUESTS or status >= HTTP_SERVER_ERROR


def read_content(
    where: str,
    response: httpx.Response,
    on_usage: Callable[[TokenUsage | None], None],
    unusable: Unusable,
) -> str:
    """Read the first choice's content, handing the usage over first.

    Args:
        where: Names the provider and model in errors.
        response: A 200 response.
        on_usage: Receives the reply's token counts; ``None`` when it reported none, or when
            the body is not a chat completion (a 200 may still be billed).
        unusable: Builds the error for a body that is not a chat completion.

    Returns:
        The content text, not yet parsed.

    Raises:
        LlmUnavailable: The body is not a chat completion, or has no choices.
        LlmRefused: The model refused, or the provider's content filter stopped the reply.
        LlmSchemaViolation: The reply was cut off or is empty.
    """
    try:
        completion = _Completion.model_validate_json(response.content)
    except ValidationError:  # its text could echo the body: never chained or rendered
        on_usage(None)  # answered 200, so it may be billed: the projection stands in
        raise unusable("the reply is not a chat completion") from None
    usage = completion.usage
    on_usage(
        None
        if usage is None
        else TokenUsage(
            input_tokens=usage.prompt_tokens or 0, output_tokens=usage.completion_tokens or 0
        )
    )
    if not completion.choices:
        raise unusable("the reply has no choices")
    choice = completion.choices[0]
    if choice.message.refusal:  # its text is never rendered
        raise LlmRefused(f"{where} refused")
    if choice.finish_reason == CONTENT_FILTER:
        raise LlmRefused(f"{where} was stopped by the provider's content filter")
    if choice.finish_reason == TRUNCATED:
        raise LlmSchemaViolation(f"{where} stopped at its length limit")
    if not choice.message.content:
        raise LlmSchemaViolation(f"{where} returned no content")
    return choice.message.content


def without_defaulted_nulls(content: str, schema: type[BaseModel]) -> str:
    """``content`` with each ``null`` sent for a defaulted field removed; as-is if not JSON."""
    try:
        reply = json.loads(content)
    except ValueError:
        return content  # the gateway reports it as a schema violation
    return json.dumps(drop_defaulted_nulls(reply, schema.model_json_schema()), ensure_ascii=False)
