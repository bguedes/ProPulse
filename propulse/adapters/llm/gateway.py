"""The LLM gateway: the only object that holds an inference client (AD-2).

``complete`` resolves the role's row, calls its provider and validates the reply's JSON text
into the caller's schema with ``model_validate_json``; model prose is never parsed.

- The caller's ``timeout_s`` is the budget for the whole call: each attempt gets what is left
  of it, capped by the row's ``timeout_s``, and a spent budget raises :class:`LlmUnavailable`.
- A schema violation or a transient failure is retried up to the row's ``max_retries``; then
  the ``fallback`` row, if any, is tried the same way. A fallback whose provider is disabled
  (no cloud key) is skipped, and the last error is raised with a note naming the keychain item.
- Any other failure is raised at once and never reaches another row: a refusal, or a
  non-transient failure such as a model that is not pulled. A local misconfiguration never
  sends the conversation to the cloud.
- An unexpected exception from a provider is raised as :class:`LlmUnavailable`, naming only
  its type; an :class:`InvalidConversation` (a caller bug) is raised as-is.

Each call emits exactly one audit entry, ``gateway.completed`` or ``gateway.failed``, through
the emitter (one stdout line, one audit row). It carries the provider, model, duration, the
hashes of the input and output, and ``{role, attempts, fallback_used}`` (plus ``error_type``
for an unexpected exception); never a prompt or an output. The cost is ``0`` unless a cloud
request was actually sent, in which case it is not recorded until metering (story 2.2).
"""

import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Final, NoReturn, Protocol

from pydantic import BaseModel, ValidationError

from propulse import observability
from propulse.adapters.llm.conversation import InvalidConversation
from propulse.config.models import ModelConfig, ModelRow
from propulse.domain.components import Component
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.ports.errors import LlmError, LlmRefused, LlmSchemaViolation, LlmUnavailable

COMPLETED_EVENT: Final = "gateway.completed"
FAILED_EVENT: Final = "gateway.failed"
STATUS_OK: Final = "ok"
STATUS_REFUSED: Final = "refused"
STATUS_SCHEMA_VIOLATION: Final = "schema_violation"
STATUS_UNAVAILABLE: Final = "unavailable"
STATUS_INVALID_REQUEST: Final = "invalid_request"
ERROR_TYPE: Final = "error_type"
MS_PER_SECOND: Final = 1000
DISABLED_NOTE: Final = (
    "fallback {row} ({provider}) was skipped: no Anthropic API key in the keychain item "
    "propulse/anthropic-api-key"
)


class ProviderClient(Protocol):
    """One provider: returns the reply's JSON text, or raises a typed ``LlmError``."""

    @property
    def enabled(self) -> bool:
        """Whether the provider can send anything at all (the cloud needs a key)."""
        ...

    @property
    def requests_sent(self) -> int:
        """How many requests this provider has sent so far."""
        ...

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> str:
        """Ask ``row``'s model for JSON matching ``schema``; the text is not validated."""
        ...


def input_hash(messages: Sequence[ChatMessage], schema: type[BaseModel]) -> str:
    """Hash the canonical JSON of the messages plus the schema's JSON Schema."""
    canonical = json.dumps(
        {
            "messages": [message.model_dump() for message in messages],
            "schema": schema.model_json_schema(),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return short_hash(canonical)


def _status(error: LlmError) -> str:
    if isinstance(error, LlmRefused):
        return STATUS_REFUSED
    if isinstance(error, LlmSchemaViolation):
        return STATUS_SCHEMA_VIOLATION
    return STATUS_UNAVAILABLE


def _may_continue(error: LlmError) -> bool:
    """Only a schema violation or a transient failure is retried or rerouted."""
    if isinstance(error, LlmSchemaViolation):
        return True
    return isinstance(error, LlmUnavailable) and error.transient


class _Call:
    """What one ``complete`` call has done so far, for its single audit entry."""

    def __init__(self, role: LlmRole, digest: str, started: float) -> None:
        self.role = role
        self.input_hash = digest
        self.started = started
        self.attempts = 0
        self.fallback_used = False
        self.used_cloud = False
        self.row: ModelRow | None = None


class Gateway:
    """Routes each role to its configured provider and model, and validates the output."""

    def __init__(
        self,
        config: ModelConfig,
        providers: Mapping[Provider, ProviderClient],
        *,
        clock: Callable[[], float] = time.monotonic,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        """Build the gateway.

        Args:
            config: The validated routing.
            providers: One client per provider.
            clock: A monotonic clock, in seconds; for tests.
            on_close: Releases the providers' connections; called by :meth:`close`.
        """
        self._config = config
        self._providers = dict(providers)
        self._clock = clock
        self._on_close = on_close

    def provider(self, provider: Provider) -> ProviderClient:
        """The client wired for ``provider``."""
        return self._providers[provider]

    def close(self) -> None:
        """Release the providers' connections."""
        if self._on_close is not None:
            self._on_close()

    def complete[T: BaseModel](
        self,
        role: LlmRole,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
    ) -> T:
        """Complete ``messages`` with the role's model into a validated ``schema`` instance.

        Args:
            role: The job being done.
            messages: The conversation.
            schema: The Pydantic model the output is validated into.
            timeout_s: The budget for the whole call, every attempt included, in seconds.

        Returns:
            The validated output.

        Raises:
            ValueError: ``timeout_s`` is not a positive finite number; nothing was called or
                emitted.
            InvalidConversation: A provider cannot send the messages as given (a caller bug).
            LlmRefused: The model refused.
            LlmSchemaViolation: The last attempt answered with invalid output.
            LlmUnavailable: The last attempt got no answer, the budget was spent, or the
                provider failed unexpectedly.
        """
        if not (math.isfinite(timeout_s) and timeout_s > 0):
            raise ValueError("timeout_s must be a positive finite number of seconds")
        call = _Call(role, input_hash(messages, schema), self._clock())
        deadline = call.started + timeout_s
        error: LlmError | None = None
        for hop, row in enumerate(self._config.chain(role)):
            provider = self._providers[row.provider]
            if hop > 0:
                if not provider.enabled:
                    if error is not None:
                        error.add_note(
                            DISABLED_NOTE.format(row=row.name, provider=row.provider.value)
                        )
                    continue
                call.fallback_used = True
            for _ in range(1 + row.max_retries):
                remaining = deadline - self._clock()
                if remaining <= 0:
                    spent = LlmUnavailable(
                        f"the {timeout_s:g}s budget for {role.value} was spent", transient=True
                    )
                    self._fail(call, spent)
                call.attempts += 1
                call.row = row
                try:
                    result = self._attempt(
                        call, provider, row, messages, schema, min(remaining, row.timeout_s)
                    )
                except LlmError as err:
                    if not _may_continue(err):
                        self._fail(call, err)
                    error = err
                    continue
                self._emit_completed(call, result)
                return result
        if error is None:  # unreachable: the role's own row is always attempted
            error = LlmUnavailable(f"no row could be tried for {role.value}")
        self._fail(call, error)

    def _attempt[T: BaseModel](
        self,
        call: _Call,
        provider: ProviderClient,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
    ) -> T:
        sent_before = provider.requests_sent
        try:
            text = provider.complete(row, messages, schema, timeout_s)
        except (LlmError, InvalidConversation) as err:
            if isinstance(err, InvalidConversation):
                self._emit_failed(call, STATUS_INVALID_REQUEST, type(err).__name__)
            raise
        except Exception as err:  # never rendered: only its type name leaves this frame
            self._emit_failed(call, STATUS_UNAVAILABLE, type(err).__name__)
            raise _Reported(
                f"{row.provider.value} model {row.model} failed unexpectedly ({type(err).__name__})"
            ) from None
        finally:
            if row.provider is Provider.ANTHROPIC and provider.requests_sent > sent_before:
                call.used_cloud = True
        try:
            return schema.model_validate_json(text)
        except ValidationError:  # its text echoes the output: never chained or rendered
            raise LlmSchemaViolation(
                f"{row.provider.value} model {row.model} did not match {schema.__name__}"
            ) from None

    def _fail(self, call: _Call, error: LlmError) -> NoReturn:
        """Emit ``gateway.failed`` for ``error`` (unless already reported), then raise it."""
        if not isinstance(error, _Reported):
            self._emit_failed(call, _status(error))
        raise error

    def _emit(
        self,
        call: _Call,
        event: str,
        *,
        status: str,
        output_hash: str | None,
        level: observability.Level,
        error_type: str | None = None,
    ) -> None:
        row = call.row
        duration_ms = max(0, round((self._clock() - call.started) * MS_PER_SECOND))
        extra = {} if error_type is None else {ERROR_TYPE: error_type}
        observability.emit(
            event,
            component=Component.GATEWAY,
            level=level,
            provider=None if row is None else row.provider.value,
            model=None if row is None else row.model,
            duration_ms=duration_ms,
            input_hash=call.input_hash,
            output_hash=output_hash,
            status=status,
            cost_micro_eur=None if call.used_cloud else 0,
            payload={
                "role": call.role.value,
                "attempts": call.attempts,
                "fallback_used": call.fallback_used,
                **extra,
            },
        )

    def _emit_completed(self, call: _Call, result: BaseModel) -> None:
        digest = short_hash(result.model_dump_json())
        self._emit(call, COMPLETED_EVENT, status=STATUS_OK, output_hash=digest, level="info")

    def _emit_failed(self, call: _Call, status: str, error_type: str | None = None) -> None:
        self._emit(
            call,
            FAILED_EVENT,
            status=status,
            output_hash=None,
            level="error",
            error_type=error_type,
        )


class _Reported(LlmUnavailable):  # noqa: N818 - internal marker, surfaces as LlmUnavailable
    """An unexpected provider exception, already emitted as ``gateway.failed``."""
