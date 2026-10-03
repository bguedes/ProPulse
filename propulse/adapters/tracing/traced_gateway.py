"""The gateway, wrapped by the LangSmith SDK's ``traceable``: one ``llm`` span per call (AD-32).

The wrapped gateway is called exactly once per call, whatever tracing does. Its outcome reaches
the caller unchanged: the validated output, or the very exception it raised. The span is named
by the role and nests under any active LangSmith run, so the Ensemble's graph spans (story 4.1)
will contain it.

What a span carries, by default: the role and the schema's name as inputs; the output hash and
the token usage as outputs; and as metadata the role, provider, model, endpoint and its host,
latency, uncached input, output and cache tokens, cost, cache hit, attempts, fallback, status,
run key, and the input and output hashes, read from the gateway's
:class:`~propulse.domain.llm_calls.LlmCallRecord`. A failed call's span has the error status
and names the exception's type only. The messages and the output are added only when the
content flag is on. Nothing in a span is ever a key.
"""

from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final, cast

from langsmith import Client
from langsmith.run_helpers import get_current_run_tree, traceable
from pydantic import BaseModel

from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.llm_calls import LlmCallRecord
from propulse.ports.llm import LLMGateway

RUN_TYPE: Final = "llm"
NO_RECORD_STATUS: Final = "no_record"
"""A call the gateway built no record for (a malformed timeout or run key it refused)."""

type FailureSink = Callable[[BaseException], None]


@dataclass(slots=True)
class _Slot:
    """Where the gateway's hook drops the record of the call running in this context."""

    record: LlmCallRecord | None = None


@dataclass(frozen=True, slots=True)
class _Outcome:
    """What the wrapped call did: its output, or the exception it raised."""

    result: BaseModel | None = None
    error: BaseException | None = None
    usage: dict[str, int] = field(default_factory=dict)


_CURRENT: ContextVar[_Slot | None] = ContextVar("propulse_traced_call", default=None)


def record_call(record: LlmCallRecord) -> None:
    """Keep ``record`` for the traced call running in this context; ignored outside one."""
    slot = _CURRENT.get()
    if slot is not None:
        slot.record = record


def _usage(record: LlmCallRecord | None) -> dict[str, int]:
    if record is None:
        return {}
    usage = record.usage
    total_input = usage.total_input_tokens
    return {
        "input_tokens": total_input,
        "output_tokens": usage.output_tokens,
        "total_tokens": total_input + usage.output_tokens,
    }


def _metadata(record: LlmCallRecord | None, error: BaseException | None) -> dict[str, Any]:
    """The span's metadata: the record's facts, never a prompt, an output or a key."""
    if record is None:
        bare: dict[str, Any] = {"status": NO_RECORD_STATUS}
        if error is not None:
            bare["error_type"] = type(error).__name__
        return bare
    usage = record.usage
    facts: dict[str, Any] = {
        "role": record.role,
        "provider": record.provider,
        "model": record.model,
        "endpoint": record.endpoint,
        "endpoint_host": record.endpoint_host,
        "latency_ms": record.duration_ms,
        "uncached_input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_tokens": usage.cache_read_tokens,
        "cache_write_tokens": usage.cache_write_tokens,
        "cost_micro_eur": record.cost_micro_eur,
        "cache_hit": record.cache_hit,
        "attempts": record.attempts,
        "fallback_used": record.fallback_used,
        "status": record.status,
        "run_key": record.run_key,
        "input_hash": record.input_hash,
        "output_hash": record.output_hash,
        "error_type": record.error_type
        if record.error_type is not None or error is None
        else type(error).__name__,
        "ls_provider": record.provider,
        "ls_model_name": record.model,
    }
    return {key: value for key, value in facts.items() if value is not None}


class TracedGateway:
    """An :class:`LLMGateway` whose every call is one LangSmith ``llm`` run, hence one span."""

    def __init__(
        self,
        gateway: LLMGateway,
        client: Client,
        *,
        content: bool,
        on_failure: FailureSink,
    ) -> None:
        """Wrap ``gateway``.

        Args:
            gateway: The gateway built with ``on_call`` = :func:`record_call`.
            client: The LangSmith client, in OpenTelemetry-only mode.
            content: Whether spans carry the messages and the output.
            on_failure: Told of a tracing failure; it never reaches the caller.
        """
        self._gateway = gateway
        self._content = content
        self._on_failure = on_failure
        self._traced = traceable(
            run_type=RUN_TYPE,
            client=client,
            process_inputs=self._inputs,
            process_outputs=self._outputs,
        )(self._call)

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        run_key: str | None = None,
    ) -> T:
        """Complete through the wrapped gateway, inside one ``llm`` span named by ``role``.

        Returns and raises exactly as the wrapped gateway does.
        """
        box: list[_Outcome] = []
        try:
            self._traced(
                role,
                messages,
                schema,
                timeout_s,
                run_key,
                box,
                langsmith_extra={"name": role.value},
            )
        except Exception as err:  # tracing failed around the call; reported, never raised
            self._on_failure(err)
        outcome = box[0] if box else None
        if outcome is None:  # the wrapped gateway was never reached: call it untraced
            return self._gateway.complete(role, messages, schema, timeout_s, run_key=run_key)
        if outcome.error is not None:
            raise outcome.error
        return cast(T, outcome.result)

    def _call(
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        run_key: str | None,
        box: list[_Outcome],
    ) -> _Outcome:
        """Run the wrapped call once; never raise, so the run ends with our own error text.

        The outcome is also put in ``box``, so :meth:`complete` has it even if tracing fails
        after this returns.
        """
        slot = _Slot()
        token = _CURRENT.set(slot)
        try:
            result = self._gateway.complete(role, messages, schema, timeout_s, run_key=run_key)
        except Exception as err:  # handed back to complete, which raises it unchanged
            outcome = _Outcome(error=err, usage=_usage(slot.record))
        else:
            outcome = _Outcome(result=result, usage=_usage(slot.record))
        finally:
            _CURRENT.reset(token)
        box.append(outcome)
        try:
            self._annotate(slot.record, outcome.error)
        except Exception as err:  # the outcome stands; the span only loses its metadata
            self._on_failure(err)
        return outcome

    @staticmethod
    def _annotate(record: LlmCallRecord | None, error: BaseException | None) -> None:
        """Put the record's facts on the current run, and its error type when it failed."""
        run = get_current_run_tree()
        if run is None:
            return
        run.add_metadata(_metadata(record, error))
        if error is not None:
            run.error = type(error).__name__

    def _inputs(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """The span's inputs: the role and the schema's name; the messages with content on."""
        role = inputs.get("role")
        schema = inputs.get("schema")
        shown: dict[str, Any] = {
            "role": role.value if isinstance(role, LlmRole) else None,
            "schema": schema.__name__ if isinstance(schema, type) else None,
        }
        if self._content:
            messages = inputs.get("messages") or ()
            shown["messages"] = [
                message.model_dump() for message in messages if isinstance(message, ChatMessage)
            ]
        return shown

    def _outputs(self, outcome: object) -> dict[str, Any]:
        """The span's outputs: the output hash and the token usage; the output with content on."""
        if not isinstance(outcome, _Outcome):
            return {}
        shown: dict[str, Any] = {}
        if outcome.usage:
            shown["usage_metadata"] = dict(outcome.usage)
        if outcome.result is not None:
            shown["output_hash"] = short_hash(outcome.result.model_dump_json())
            if self._content:
                shown["output"] = outcome.result.model_dump(mode="json")
        return shown
