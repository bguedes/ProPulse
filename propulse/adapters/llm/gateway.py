"""The LLM gateway: the only object that holds an inference client (AD-2).

``complete`` resolves the role's row, calls its provider and validates the reply's JSON text
into the caller's schema with ``model_validate_json``; model prose is never parsed.

- The caller's ``timeout_s`` is the budget for the whole call: each attempt gets what is left
  of it, capped by the row's ``timeout_s``, and a spent budget raises :class:`LlmUnavailable`.
- A schema violation or a transient failure is retried up to the row's ``max_retries``; then
  the ``fallback`` row, if any, is tried the same way. A fallback whose provider is disabled
  (no key) is skipped, and the last error is raised with a note naming where the key is read.
- Any other failure is raised at once and never reaches another row: a refusal, a refused
  cost cap, or a non-transient failure such as a model that is not pulled. A local
  misconfiguration never sends the conversation to a hosted model.
- An unexpected exception from a provider is raised as :class:`LlmUnavailable`, naming only
  its type; an :class:`InvalidConversation` (a caller bug) is raised as-is. The conversation's
  shape is checked once, before any row is tried, whatever the provider.

Rows run on Ollama, LM Studio, Anthropic, or an OpenAI-compatible endpoint declared in
``providers.toml``: one client per provider, plus one per declared endpoint.

Cost (AD-4). Before the first hosted request of a row its input is counted with
``count_tokens``, once per row per call; retries reuse the count. Anthropic counts exactly; an
OpenAI-compatible endpoint answers the byte estimate (UTF-8 bytes / 3), a deliberate
overestimate for typical prose, not a strict bound. A count that fails with a typed error
raises it as-is (a 400, a missing key); an unexpected exception is a transient
:class:`LlmUnavailable` naming its type. Nothing is sent either way. The :class:`CostMeter`
then projects the request's cost and reserves it under one lock, or refuses with
:class:`CostCapExceeded`: never retried, never rerouted. The reservation is released when the
actual cost is recorded, or when the request is over, whatever its outcome. Local requests are
never counted or blocked. Every provider request that reported usage is recorded in the
ledger: the actual cost for a hosted request, 0 for a local one; a hosted request that was sent
but reported no usage is recorded at its projection, flagged ``estimated``. When a fallback
hop fails, the first failure of the role's own row is attached to the raised error as a note.

Each call emits exactly one audit entry, ``gateway.completed`` or ``gateway.failed``, through
the emitter (one stdout line, one audit row). It carries the provider, model, duration, the
hashes of the input and output, the caller's ``run_key``, the actual ``cost_micro_eur`` of
every request the call sent (0 when all were local), and ``{role, attempts, fallback_used}``
(plus ``error_type`` for an unexpected exception); a hosted row adds its ``endpoint_host``, and
an OpenAI-compatible row its ``endpoint``; a call that took longer than
:data:`SLOW_PATH_THRESHOLD_MS` adds ``slow_path: true`` (story 4.7). Never a prompt, an output
or a key.

The optional ``on_call`` hook (story 4.8) receives the same facts once per call, as a frozen
:class:`~propulse.domain.llm_calls.LlmCallRecord` built beside that audit entry, plus the token
usage summed over the call's requests. The opt-in tracing adapter reads it; the gateway knows
nothing of tracing. A hook that raises is ignored: it never changes the call's outcome.
"""

import contextlib
import json
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Final, NoReturn, Protocol, runtime_checkable

from pydantic import BaseModel, ValidationError

from propulse import observability
from propulse.adapters.llm.conversation import InvalidConversation, check_conversation
from propulse.adapters.llm.metering import CostMeter, Now, Reservation
from propulse.config.models import ModelConfig, ModelConfigError, ModelRow
from propulse.config.pricing import Pricing
from propulse.domain.components import Component
from propulse.domain.cost import TokenUsage
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.domain.llm_calls import LlmCallRecord
from propulse.ports.cost import CostLedger
from propulse.ports.errors import (
    CostCapExceeded,
    LlmBudgetSpent,
    LlmError,
    LlmRefused,
    LlmSchemaViolation,
    LlmUnavailable,
)

COMPLETED_EVENT: Final = "gateway.completed"
FAILED_EVENT: Final = "gateway.failed"
STATUS_OK: Final = "ok"
STATUS_REFUSED: Final = "refused"
STATUS_SCHEMA_VIOLATION: Final = "schema_violation"
STATUS_UNAVAILABLE: Final = "unavailable"
STATUS_INVALID_REQUEST: Final = "invalid_request"
STATUS_COST_CAP: Final = "cost_cap"
ERROR_TYPE: Final = "error_type"
MS_PER_SECOND: Final = 1000
SLOW_PATH: Final = "slow_path"
SLOW_PATH_THRESHOLD_MS: Final = 60 * MS_PER_SECOND  # story 4.7: a call over 60 s is tagged
RUN_KEY: Final = re.compile(r"[0-9a-f]{16}")
EARLIER_FAILURE_NOTE: Final = "the fallback {row} was reached after {earlier} failed: {error}"
DISABLED_NOTE: Final = "fallback {row} ({provider}) was skipped: {reason}"
ANTHROPIC_NO_KEY: Final = "no Anthropic API key in the keychain item propulse/anthropic-api-key"
ENDPOINT_NO_KEY: Final = "no API key in {variable}"
ENDPOINT: Final = "endpoint"
ENDPOINT_HOST: Final = "endpoint_host"

type OnCall = Callable[[LlmCallRecord], None]


class ProviderClient(Protocol):
    """One provider: returns the reply's JSON text, or raises a typed ``LlmError``.

    Each response's usage goes to ``on_usage`` before the reply is checked; ``None`` means a
    request was sent but no usage came back (a timeout, a dropped connection, a 5xx).
    """

    @property
    def enabled(self) -> bool:
        """Whether the provider can send anything at all (a hosted one needs a key)."""
        ...

    @property
    def requests_sent(self) -> int:
        """How many message requests this provider has sent so far; counts excluded."""
        ...

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        """Count the input tokens of the request ``complete`` would send; hosted rows only."""
        ...

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        """Ask ``row``'s model for JSON matching ``schema``; the text is not validated."""
        ...


@runtime_checkable
class HostedClient(Protocol):
    """A hosted provider: it names the one host its requests go to, for audit and egress."""

    @property
    def host(self) -> str:
        """The host every request goes to."""
        ...


def _disabled_reason(row: ModelRow, config: ModelConfig) -> str:
    """Where the missing key of ``row``'s provider is read from."""
    endpoint = config.endpoints.get(row.endpoint or "")
    if row.provider is Provider.OPENAI_COMPATIBLE and endpoint is not None:
        return ENDPOINT_NO_KEY.format(variable=endpoint.key_variable)
    return ANTHROPIC_NO_KEY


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


def is_slow_path(duration_ms: int) -> bool:
    """Whether a call that took ``duration_ms`` is tagged ``slow_path`` in its audit entry."""
    return duration_ms > SLOW_PATH_THRESHOLD_MS


def _status(error: LlmError) -> str:
    if isinstance(error, LlmRefused):
        return STATUS_REFUSED
    if isinstance(error, LlmSchemaViolation):
        return STATUS_SCHEMA_VIOLATION
    if isinstance(error, CostCapExceeded):
        return STATUS_COST_CAP
    return STATUS_UNAVAILABLE


def _may_continue(error: LlmError) -> bool:
    """Only a schema violation or a transient failure is retried or rerouted."""
    if isinstance(error, LlmSchemaViolation):
        return True
    return isinstance(error, LlmUnavailable) and error.transient


class _Call:
    """What one ``complete`` call has done so far, for its single audit entry."""

    def __init__(
        self, role: LlmRole, digest: str, started: float, run_key: str | None, budget_s: float
    ) -> None:
        self.role = role
        self.input_hash = digest
        self.started = started
        self.budget_s = budget_s
        self.run_key = run_key
        self.attempts = 0
        self.fallback_used = False
        self.cost_micro_eur = 0
        self.usage = TokenUsage()
        self.row: ModelRow | None = None
        self.counts: dict[str, int] = {}
        self.first_error: LlmError | None = None
        self.first_row: ModelRow | None = None


def _budget_spent(call: _Call, cause: LlmError | None = None) -> LlmBudgetSpent:
    """The call's budget is spent; ``cause``, the last attempt's failure, is kept as a note."""
    spent = LlmBudgetSpent(
        f"the {call.budget_s:g}s budget for {call.role.value} was spent", budget_s=call.budget_s
    )
    if cause is not None:
        spent.add_note(f"the last attempt failed: {cause}")
        for note in getattr(cause, "__notes__", ()):
            spent.add_note(note)
        spent.__cause__ = cause
    return spent


class Gateway:
    """Routes each role to its configured provider and model, and validates the output."""

    def __init__(
        self,
        config: ModelConfig,
        providers: Mapping[Provider, ProviderClient],
        *,
        endpoints: Mapping[str, ProviderClient] | None = None,
        pricing: Pricing,
        ledger: CostLedger,
        clock: Callable[[], float] = time.monotonic,
        now: Now | None = None,
        on_close: Callable[[], None] | None = None,
        on_call: OnCall | None = None,
    ) -> None:
        """Build the gateway.

        Args:
            config: The validated routing.
            providers: One client per provider; ``openai_compatible`` rows use ``endpoints``.
            endpoints: One client per declared endpoint, by name.
            pricing: The pinned rates and the monthly cap.
            ledger: Where spend is read and recorded.
            clock: A monotonic clock, in seconds; for tests.
            now: The wall clock deciding the ledger month; UTC now by default.
            on_close: Releases the providers' connections; called by :meth:`close`.
            on_call: Receives one record per ``complete`` call, at its end; ``None`` by
                default. It is called in the calling thread; what it raises is ignored.

        Raises:
            PricingError: A hosted row's model has no rates.
            ModelConfigError: An ``openai_compatible`` row's endpoint has no client.
            ValueError: A row's provider has no client in ``providers``.
        """
        pricing.require_models(config)
        self._endpoints = dict(endpoints or {})
        self._providers = dict(providers)
        for row in config.rows.values():
            if row.provider is Provider.OPENAI_COMPATIBLE:
                if row.endpoint not in self._endpoints:
                    raise ModelConfigError(
                        f"models.toml: [roles.{row.name}] names the endpoint {row.endpoint!r}, "
                        "which has no client: declare it in providers.toml"
                    )
            elif row.provider not in self._providers:
                raise ValueError(
                    f"models.toml: [roles.{row.name}] runs on {row.provider.value}, "
                    "which has no client in the gateway"
                )
        self._config = config
        self._meter = (
            CostMeter(pricing, ledger) if now is None else CostMeter(pricing, ledger, now=now)
        )
        self._clock = clock
        self._on_close = on_close
        self._on_call = on_call

    @property
    def meter(self) -> CostMeter:
        """The cost meter: projections, reservations and ledger entries."""
        return self._meter

    def provider(self, provider: Provider) -> ProviderClient:
        """The client wired for ``provider``."""
        return self._providers[provider]

    def endpoint(self, name: str) -> ProviderClient:
        """The client wired for the declared endpoint ``name``."""
        return self._endpoints[name]

    def hosted_hosts(self) -> frozenset[str]:
        """Every host a hosted client of this gateway can send a request to (egress, AD-5)."""
        clients = [client for provider, client in self._providers.items() if not provider.is_local]
        clients += self._endpoints.values()
        return frozenset(client.host for client in clients if isinstance(client, HostedClient))

    def _client(self, row: ModelRow) -> ProviderClient:
        """The client ``row`` is sent through: its endpoint's, or its provider's."""
        if row.provider is Provider.OPENAI_COMPATIBLE:
            return self._endpoints[row.endpoint or ""]
        return self._providers[row.provider]

    def _host(self, row: ModelRow) -> str | None:
        """The host a hosted ``row`` is sent to; ``None`` for a local row."""
        if row.provider.is_local:
            return None
        client = self._client(row)
        return client.host if isinstance(client, HostedClient) else None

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
        *,
        run_key: str | None = None,
    ) -> T:
        """Complete ``messages`` with the role's model into a validated ``schema`` instance.

        Args:
            role: The job being done.
            messages: The conversation.
            schema: The Pydantic model the output is validated into.
            timeout_s: The budget for the whole call, every attempt included, in seconds.
            run_key: The caller's run key (16 lowercase hex characters), carried to the
                ledger and the audit entry.

        Returns:
            The validated output.

        Raises:
            ValueError: ``timeout_s`` is not a positive finite number, or ``run_key`` is
                malformed; nothing was called or emitted.
            InvalidConversation: A provider cannot send the messages as given (a caller bug).
            CostCapExceeded: A hosted request could overshoot the monthly cap; it was not sent.
            LlmRefused: The model refused.
            LlmSchemaViolation: The last attempt answered with invalid output.
            LlmUnavailable: The last attempt got no answer, the budget was spent, the tokens
                could not be counted, the ledger could not be read, or the provider failed
                unexpectedly.
        """
        if not (math.isfinite(timeout_s) and timeout_s > 0):
            raise ValueError("timeout_s must be a positive finite number of seconds")
        if run_key is not None and RUN_KEY.fullmatch(run_key) is None:
            raise ValueError("run_key must be 16 lowercase hexadecimal characters")
        call = _Call(role, input_hash(messages, schema), self._clock(), run_key, timeout_s)
        self._check_conversation(call, messages)
        deadline = call.started + timeout_s
        error: LlmError | None = None
        for hop, row in enumerate(self._config.chain(role)):
            provider = self._client(row)
            if hop > 0 and not provider.enabled:
                if error is not None:
                    error.add_note(
                        DISABLED_NOTE.format(
                            row=row.name,
                            provider=row.provider.value,
                            reason=_disabled_reason(row, self._config),
                        )
                    )
                continue
            for _ in range(1 + row.max_retries):
                remaining = deadline - self._clock()
                if remaining <= 0:
                    self._fail(call, _budget_spent(call))
                call.attempts += 1
                call.row = row
                call.fallback_used = call.fallback_used or hop > 0  # set with the row it names
                try:
                    result = self._attempt(call, provider, row, messages, schema, deadline)
                except LlmError as err:
                    if hop == 0 and call.first_error is None:
                        call.first_error, call.first_row = err, row
                    if isinstance(err, LlmBudgetSpent) or not _may_continue(err):
                        self._fail(call, err)
                    error = err
                    continue
                self._emit_completed(call, result)
                return result
        if error is None:  # unreachable: the role's own row is always attempted
            error = LlmUnavailable(f"no row could be tried for {role.value}")
        if isinstance(error, LlmUnavailable) and error.transient and deadline <= self._clock():
            error = _budget_spent(call, error)  # the last attempt ran into the deadline
        self._fail(call, error)

    def _attempt[T: BaseModel](
        self,
        call: _Call,
        provider: ProviderClient,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[T],
        deadline: float,
    ) -> T:
        """One attempt on ``row``: a hosted one is counted and reserved before it is sent.

        Raises:
            LlmBudgetSpent: The budget ran out since the caller's check; nothing was sent.
        """
        remaining = deadline - self._clock()
        if remaining <= 0:  # the clock moved on since the loop's check
            raise _budget_spent(call)
        timeout_s = min(remaining, row.timeout_s)
        if row.provider.is_local:  # never counted, never blocked
            return self._send(call, provider, row, messages, schema, timeout_s)
        counted = self._count(call, provider, row, messages, schema, timeout_s)
        projection = self._meter.project(row, counted)
        self._require_budget(call, deadline)
        with self._meter.reserve(projection) as reservation:
            remaining = self._require_budget(call, deadline)
            return self._send(
                call,
                provider,
                row,
                messages,
                schema,
                min(remaining, row.timeout_s),
                reservation=reservation,
                counted=counted,
            )

    def _require_budget(self, call: _Call, deadline: float) -> float:
        """What is left of the budget after counting; raise when nothing is.

        Raises:
            LlmUnavailable: The budget was spent (transient); nothing was sent.
        """
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise LlmBudgetSpent(
                f"the budget for {call.role.value} was spent counting tokens",
                budget_s=call.budget_s,
            )
        return remaining

    def _count(
        self,
        call: _Call,
        provider: ProviderClient,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        """Count the request's input tokens once per row per call; nothing is sent.

        Raises:
            InvalidConversation: The messages cannot be sent (a caller bug).
            LlmError: The count failed with a typed error, raised as-is.
            LlmUnavailable: The count failed unexpectedly (transient, type name only).
        """
        if row.name in call.counts:
            return call.counts[row.name]
        try:
            counted = provider.count_tokens(row, messages, schema, timeout_s)
        except InvalidConversation as err:
            self._emit_failed(call, STATUS_INVALID_REQUEST, type(err).__name__)
            raise
        except LlmError:
            raise
        except Exception as err:  # never rendered: only its type name leaves this frame
            raise LlmUnavailable(
                f"{row.provider.value} model {row.model}: the input tokens could not be counted "
                f"({type(err).__name__}), so nothing was sent",
                transient=True,
            ) from None
        call.counts[row.name] = counted
        return counted

    def _send[T: BaseModel](
        self,
        call: _Call,
        provider: ProviderClient,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[T],
        timeout_s: float,
        *,
        reservation: Reservation | None = None,
        counted: int = 0,
    ) -> T:
        """Send the request, record its usage, and validate the reply into ``schema``."""
        reported = False

        def on_usage(usage: TokenUsage | None) -> None:
            nonlocal reported
            reported = True
            if usage is not None:
                call.usage = call.usage.plus(usage)
                cost = self._meter.record(call.role, row, call.run_key, usage, reservation)
            elif reservation is not None:  # sent, no usage: the projection stands in
                cost = self._meter.record_estimate(
                    call.role, row, call.run_key, reservation, counted
                )
            else:
                return
            call.cost_micro_eur += cost

        sent_before = provider.requests_sent
        try:
            text = provider.complete(row, messages, schema, timeout_s, on_usage=on_usage)
        except (LlmError, InvalidConversation) as err:
            if isinstance(err, InvalidConversation):
                self._emit_failed(call, STATUS_INVALID_REQUEST, type(err).__name__)
            raise
        except Exception as err:  # never rendered: only its type name leaves this frame
            if not reported and provider.requests_sent > sent_before:
                self._record_unmetered(on_usage)
            self._emit_failed(call, STATUS_UNAVAILABLE, type(err).__name__)
            raise _Reported(
                f"{row.provider.value} model {row.model} failed unexpectedly ({type(err).__name__})"
            ) from None
        try:
            return schema.model_validate_json(text)
        except ValidationError:  # its text echoes the output: never chained or rendered
            raise LlmSchemaViolation(
                f"{row.provider.value} model {row.model} did not match {schema.__name__}"
            ) from None

    @staticmethod
    def _record_unmetered(on_usage: Callable[[TokenUsage | None], None]) -> None:
        """Record a sent request that reported no usage, while its failure is being reported.

        The meter never raises; should it, the provider's original failure still wins, so the
        call keeps its single ``gateway.failed`` entry.
        """
        with contextlib.suppress(Exception):  # the failure being reported must not be replaced
            on_usage(None)

    def _check_conversation(self, call: _Call, messages: Sequence[ChatMessage]) -> None:
        """Refuse a badly shaped conversation once, before any row is tried.

        Raises:
            InvalidConversation: The turns are out of order (a caller bug); nothing was sent.
        """
        try:
            check_conversation(messages)
        except InvalidConversation as err:
            self._emit_failed(call, STATUS_INVALID_REQUEST, type(err).__name__)
            raise

    def _fail(self, call: _Call, error: LlmError) -> NoReturn:
        """Emit ``gateway.failed`` for ``error`` (unless already reported), then raise it.

        A cap refusal or an unavailable fallback carries the first failure of the role's own
        row as a note, so the caller sees why the fallback was reached.
        """
        first, first_row = call.first_error, call.first_row
        if (
            call.fallback_used
            and first is not None
            and first_row is not None
            and error is not first
            and isinstance(error, CostCapExceeded | LlmUnavailable)
        ):
            where = "?" if call.row is None else call.row.name
            error.add_note(
                EARLIER_FAILURE_NOTE.format(row=where, earlier=first_row.name, error=first)
            )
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
        extra: dict[str, str] = {} if error_type is None else {ERROR_TYPE: error_type}
        host = None if row is None else self._host(row)
        if host is not None:
            extra[ENDPOINT_HOST] = host
        if row is not None and row.endpoint is not None:
            extra[ENDPOINT] = row.endpoint
        slow: dict[str, bool] = {SLOW_PATH: True} if is_slow_path(duration_ms) else {}
        self._notify(call, status, output_hash, duration_ms, host, error_type)
        observability.emit(
            event,
            component=Component.GATEWAY,
            level=level,
            provider=None if row is None else row.provider.value,
            model=None if row is None else row.model,
            duration_ms=duration_ms,
            run_key=call.run_key,
            input_hash=call.input_hash,
            output_hash=output_hash,
            status=status,
            cost_micro_eur=call.cost_micro_eur,
            payload={
                "role": call.role.value,
                "attempts": call.attempts,
                "fallback_used": call.fallback_used,
                **extra,
                **slow,
            },
        )

    def _notify(
        self,
        call: _Call,
        status: str,
        output_hash: str | None,
        duration_ms: int,
        host: str | None,
        error_type: str | None,
    ) -> None:
        """Hand the call's final record to ``on_call``; whatever it raises is ignored."""
        if self._on_call is None:
            return
        row = call.row
        record = LlmCallRecord(
            role=call.role.value,
            status=status,
            duration_ms=duration_ms,
            attempts=call.attempts,
            fallback_used=call.fallback_used,
            cost_micro_eur=call.cost_micro_eur,
            input_hash=call.input_hash,
            usage=call.usage,
            provider=None if row is None else row.provider.value,
            model=None if row is None else row.model,
            endpoint=None if row is None else row.endpoint,
            endpoint_host=host,
            run_key=call.run_key,
            output_hash=output_hash,
            error_type=error_type,
        )
        with contextlib.suppress(Exception):  # tracing must never change a call's outcome
            self._on_call(record)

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
