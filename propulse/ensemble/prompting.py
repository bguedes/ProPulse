"""Each node's messages, composed with a ``langchain-core`` prompt template (AD-12).

The system message is the adapter's prompt file, taken literally (a
:class:`~langchain_core.messages.SystemMessage`, never parsed as a template); the user message
is :data:`~propulse.ensemble.prompt_files.USER_TEMPLATE`, filled with the run's inputs exactly as
the baseline adaptation fills its own: the Offer, the target language, the keywords and the CV
prepared by :func:`~propulse.domain.keywords.prepare`, each block body JSON whose ``<`` are
escaped, so a text can never close its block or open another.

The Judge's template (story 4.3) is its prompt, literally, then
:data:`~propulse.ensemble.prompt_files.JUDGE_TEMPLATE`: the same Offer, language and keyword
blocks, then the survivors, each its adapter and its gated CV, in adapter order.

A template is formatted, never invoked as a runnable, so composing a prompt records no trace
run carrying CV text (AD-32). The messages are then converted to the gateway's
:class:`~propulse.domain.llm.ChatMessage`: no LangChain chat model exists anywhere.
"""

import json
from collections.abc import Mapping, Sequence
from typing import Final

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate

from propulse.domain.adaptation import AdaptInputs
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.keywords import prepare
from propulse.domain.llm import ChatMessage, MessageRole
from propulse.ensemble.prompt_files import (
    CANDIDATES_VARIABLE,
    CV_VARIABLE,
    JUDGE_TEMPLATE,
    KEYWORDS_VARIABLE,
    LANGUAGE_VARIABLE,
    OFFER_VARIABLE,
    USER_TEMPLATE,
)

_ESCAPED_LT: Final = "\\u003c"
_ROLES: Final[dict[str, MessageRole]] = {"system": "system", "human": "user", "ai": "assistant"}


def json_block(value: object) -> str:
    """``value`` as JSON whose ``<`` are escaped, so it cannot forge a delimiter."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", _ESCAPED_LT)


def build_template(system_prompt: str) -> ChatPromptTemplate:
    """The adapter's template: its prompt, literally, then the four-block user turn."""
    return ChatPromptTemplate.from_messages(
        [SystemMessage(content=system_prompt), ("human", USER_TEMPLATE)]
    )


def to_chat_messages(messages: Sequence[BaseMessage]) -> list[ChatMessage]:
    """Convert LangChain messages to the gateway's own.

    Raises:
        ValueError: A message is not a system, human or AI message, or its content is not text.
    """
    converted: list[ChatMessage] = []
    for message in messages:
        role = _ROLES.get(message.type)
        if role is None or not isinstance(message.content, str):
            raise ValueError(f"a {message.type} message cannot be sent to the gateway")
        converted.append(ChatMessage(role=role, content=message.content))
    return converted


def adapter_messages(template: ChatPromptTemplate, inputs: AdaptInputs) -> list[ChatMessage]:
    """The adapter's system prompt and user turn for ``inputs``, as gateway messages.

    Args:
        template: The adapter's template, from :func:`build_template`.
        inputs: The run's inputs, shared by the three adapters.

    Returns:
        The two messages of the adapter's only call.
    """
    prepared = prepare(inputs.cv_document, inputs.keywords)
    offer = {"title": inputs.title, "company": inputs.company, "description": inputs.description}
    formatted = template.format_messages(
        **{
            OFFER_VARIABLE: json_block(offer),
            LANGUAGE_VARIABLE: inputs.target_language,
            KEYWORDS_VARIABLE: json_block(list(inputs.keywords)),
            CV_VARIABLE: json_block(prepared.model_dump(mode="json")),
        }
    )
    return to_chat_messages(formatted)


def build_judge_template(system_prompt: str) -> ChatPromptTemplate:
    """The Judge's template: its prompt, literally, then the four-block user turn."""
    return ChatPromptTemplate.from_messages(
        [SystemMessage(content=system_prompt), ("human", JUDGE_TEMPLATE)]
    )


def judge_messages(
    template: ChatPromptTemplate,
    inputs: AdaptInputs,
    survivors: Mapping[EnsembleAdapter, CvDocument],
) -> list[ChatMessage]:
    """The Judge's system prompt and user turn for these survivors, as gateway messages.

    Args:
        template: The Judge's template, from :func:`build_judge_template`.
        inputs: The run's inputs.
        survivors: Each survivor's gated CV, by adapter, in adapter order.

    Returns:
        The two messages of the Judge's only call.
    """
    offer = {"title": inputs.title, "company": inputs.company, "description": inputs.description}
    candidates = [
        {"adapter": adapter.value, "cv": cv.model_dump(mode="json")}
        for adapter, cv in survivors.items()
    ]
    formatted = template.format_messages(
        **{
            OFFER_VARIABLE: json_block(offer),
            LANGUAGE_VARIABLE: inputs.target_language,
            KEYWORDS_VARIABLE: json_block(list(inputs.keywords)),
            CANDIDATES_VARIABLE: json_block(candidates),
        }
    )
    return to_chat_messages(formatted)
