"""The LLM port: the one door every model call goes through (AD-2).

Callers name a role, pass the messages and the Pydantic model they expect back, and receive a
validated instance or a typed error from :mod:`propulse.ports.errors`. They never see raw text
and never choose a provider or a model.
"""

from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel

from propulse.domain.llm import ChatMessage, LlmRole


class LLMGateway(Protocol):
    """Completes a conversation into a validated structured output."""

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        """Ask the model configured for ``role`` for an output matching ``schema``.

        Args:
            role: The job being done; the configuration picks the provider and the model.
            messages: The conversation, in order.
            schema: The Pydantic model the output is validated into.
            timeout_s: The caller's budget for the whole call, every attempt included, in
                seconds; the configured timeout caps each attempt.
            run_key: The caller's run key (16 lowercase hex characters), carried to the cost
                ledger and the audit entry.

        Returns:
            The validated output.

        Raises:
            LlmUnavailable: No configured model answered.
            LlmRefused: The model refused; not retried and not rerouted.
            LlmSchemaViolation: No answer matched ``schema``.
            CostCapExceeded: A cloud request could overshoot the monthly cap, so it was not
                sent; not retried and not rerouted. Its message names the amounts in EUR.
            ValueError: ``timeout_s`` or ``run_key`` is malformed; nothing was called.
        """
        ...
