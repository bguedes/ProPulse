"""What one LLM gateway call did, as one immutable record (story 4.8, AD-32).

The gateway hands one :class:`LlmCallRecord` to its optional ``on_call`` hook at the end of every
``complete`` call, whatever its outcome. The record carries the same facts as the call's audit
entry (``gateway.completed`` or ``gateway.failed``) plus the summed token usage, and never a
prompt, an output or a key: the hashes stand in for the text.
"""

from dataclasses import dataclass, field

from propulse.domain.cost import TokenUsage


@dataclass(frozen=True, slots=True)
class LlmCallRecord:
    """The final state of one gateway call.

    Attributes:
        role: The :class:`~propulse.domain.llm.LlmRole` value.
        status: ``ok``, or the failure's status (``unavailable``, ``schema_violation``, ...).
        duration_ms: The whole call's latency, every attempt included, in milliseconds.
        attempts: How many provider attempts were made.
        fallback_used: Whether a fallback row was tried.
        cost_micro_eur: The actual cost of every request the call sent.
        input_hash: The short hash of the messages plus the schema.
        usage: The token usage summed over every request that reported it.
        provider: The last attempted row's provider; ``None`` when no row was attempted.
        model: The last attempted row's model; ``None`` when no row was attempted.
        endpoint: The ``providers.toml`` endpoint of an ``openai_compatible`` row.
        endpoint_host: The host a hosted row is sent to; ``None`` for a local row.
        run_key: The caller's run key, if any.
        output_hash: The short hash of the validated output; ``None`` on a failure.
        error_type: The class name of an unexpected provider exception, if any.
    """

    role: str
    status: str
    duration_ms: int
    attempts: int
    fallback_used: bool
    cost_micro_eur: int
    input_hash: str
    usage: TokenUsage = field(default_factory=TokenUsage)
    provider: str | None = None
    model: str | None = None
    endpoint: str | None = None
    endpoint_host: str | None = None
    run_key: str | None = None
    output_hash: str | None = None
    error_type: str | None = None

    @property
    def ok(self) -> bool:
        """Whether the call returned a validated output."""
        return self.output_hash is not None

    @property
    def cache_hit(self) -> bool:
        """Whether any request read input tokens from the provider's prompt cache."""
        return self.usage.cache_read_tokens > 0
