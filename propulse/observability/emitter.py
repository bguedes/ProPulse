"""The single structured emitter (AD-18): one call, one stdout line, one audit row.

Components report what they did only through :func:`emit`. Each call validates one
:class:`AuditEntry`, writes it to stdout as one JSON line without ``detail``, then hands it to
the process's :class:`AuditSink`, when one is configured. A sink failure is reported on stdout
by its type name only and never reaches the caller: a stage's own error path emits, and an
audit failure must not replace the stage's failure. A failing stdout (closed, missing, a broken
pipe, an unencodable console) never reaches the caller either: it is named on stderr and the
entry still goes to the sink. Lines are ASCII-only JSON. Exception messages and chains are
never rendered, because a store error's cause can carry SQL and row data.
"""

import sys
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.observability.envelope import (
    Actor,
    AuditEntry,
    Level,
    PayloadInput,
    format_timestamp,
    unix_ms,
)
from propulse.observability.sink import AuditSink

Clock = Callable[[], datetime]

AUDIT_WRITE_FAILED: Final = "observability.audit_write_failed"
ERROR_TYPE: Final = "error_type"
LOST_COUNT: Final = "lost_count"
STDOUT_FAILED: Final = "observability: an audit line could not be written to stdout"


_COLLECTED: ContextVar[tuple[list[AuditEntry], ...]] = ContextVar("audit_collected", default=())
"""The open :func:`collecting` scopes of this context, innermost last."""


def system_clock() -> datetime:
    """Return the current UTC time."""
    return datetime.now(UTC)


@contextmanager
def collecting() -> Iterator[list[AuditEntry]]:
    """Collect every entry emitted in this context (thread) while the scope is open.

    A caller that composes several audited operations names their entries by id in one
    correlation entry of its own (story 9.5); nothing else changes about how they are written.

    Yields:
        The entries emitted so far in this scope, in order; read it once the scope closes.
    """
    entries: list[AuditEntry] = []
    token = _COLLECTED.set((*_COLLECTED.get(), entries))
    try:
        yield entries
    finally:
        _COLLECTED.reset(token)


class _Emitter:
    """The process's sink and clock, and the lock that keeps stdout lines whole."""

    def __init__(self) -> None:
        self._config_lock = threading.Lock()
        self._stdout_lock = threading.Lock()
        self._sink: AuditSink | None = None
        self._clock: Clock = system_clock

    def configure(self, sink: AuditSink | None, clock: Clock | None) -> None:
        with self._config_lock:
            self._sink = sink
            if clock is not None:
                self._clock = clock

    def settings(self) -> tuple[AuditSink | None, Clock]:
        with self._config_lock:
            return self._sink, self._clock

    def write_line(self, line: str) -> None:
        """Write one line to stdout; a failing stdout never reaches the emitting component."""
        with self._stdout_lock:
            try:
                stream = sys.stdout
                stream.write(f"{line}\n")
                stream.flush()
            except Exception as err:  # closed, None, broken pipe or unencodable stdout
                _note_on_stderr(STDOUT_FAILED, err)


def _note_on_stderr(what: str, err: BaseException) -> None:
    """Best effort: name a failure that stdout cannot carry on stderr, by type name only."""
    try:
        sys.stderr.write(f"{what} ({type(err).__name__})\n")
        sys.stderr.flush()
    except Exception:  # both output streams are gone: nothing is left to tell
        pass


_EMITTER: Final = _Emitter()


def configure(sink: AuditSink | None, *, clock: Clock | None = None) -> None:
    """Set the process's audit sink, and its clock when one is given.

    Args:
        sink: Where entries are persisted; ``None`` sends them to stdout only.
        clock: Returns the current timezone-aware time. ``None`` keeps the current clock,
            which is the system UTC clock until one is injected; pass ``system_clock`` to
            restore it.
    """
    _EMITTER.configure(sink, clock)


def describe_error(exc: BaseException) -> dict[str, str]:
    """Describe an error for a payload: its class name only, never its message or chain.

    Args:
        exc: The error to describe.

    Returns:
        ``{"error_type": <class name>}``.
    """
    return {ERROR_TYPE: type(exc).__name__}


def emit(
    event: str,
    *,
    component: Component,
    level: Level = "info",
    actor: Actor = "system",
    offer_id: UUID | None = None,
    run_key: str | None = None,
    input_hash: str | None = None,
    output_hash: str | None = None,
    status: str | None = None,
    duration_ms: int | None = None,
    cost_micro_eur: int | None = None,
    provider: str | None = None,
    model: str | None = None,
    payload: Mapping[str, PayloadInput] | None = None,
    detail: Mapping[str, object] | None = None,
) -> AuditEntry:
    """Validate one audit entry, write it to stdout, then hand it to the sink.

    Args:
        event: A dotted lowercase name, for example ``stage.completed``.
        component: The emitting component.
        level: The severity; ``info`` by default.
        actor: ``system`` by default, ``bruno`` for his own actions.
        offer_id: The offer concerned, if any.
        run_key: The run's key: 16 lowercase hex characters.
        input_hash: A short hash of the inputs.
        output_hash: A short hash of the outputs.
        status: A short outcome label.
        duration_ms: The duration in milliseconds, not negative.
        cost_micro_eur: The cost in micro-euros, not negative.
        provider: The model provider, for LLM calls.
        model: The model name, for LLM calls.
        payload: Short scalars (strings of at most 200 characters) or flat lists of them;
            shown on stdout.
        detail: Any JSON object; written to the audit row only, never to stdout.

    Returns:
        The entry that was written.

    Raises:
        ValueError: The entry is invalid; nothing was written.
    """
    sink, clock = _EMITTER.settings()
    now = clock()
    entry = AuditEntry(
        id=uuid7(unix_ms(now)),
        timestamp=format_timestamp(now),
        component=component,
        level=level,
        event=event,
        actor=actor,
        offer_id=offer_id,
        run_key=run_key,
        input_hash=input_hash,
        output_hash=output_hash,
        status=status,
        duration_ms=duration_ms,
        cost_micro_eur=cost_micro_eur,
        provider=provider,
        model=model,
        payload=payload,
        detail=detail,
    )
    for scope in _COLLECTED.get():
        scope.append(entry)
    _EMITTER.write_line(entry.stdout_line())  # never raises: the sink is always reached
    if sink is not None:
        _record(sink, entry, clock)
    return entry


def _write_failure(component: Component, clock: Clock, payload: Mapping[str, PayloadInput]) -> None:
    """Write one ``observability.audit_write_failed`` line to stdout only; never raises."""
    try:
        now = clock()
        failure = AuditEntry(
            id=uuid7(unix_ms(now)),
            timestamp=format_timestamp(now),
            component=component,
            level="error",
            event=AUDIT_WRITE_FAILED,
            actor="system",
            payload=payload,
        )
    except Exception as err:  # a broken clock must not turn a reported loss into a raise
        _note_on_stderr(AUDIT_WRITE_FAILED, err)
        return
    _EMITTER.write_line(failure.stdout_line())


def _record(sink: AuditSink, entry: AuditEntry, clock: Clock) -> None:
    """Hand ``entry`` to ``sink``; on failure, report the failure's type name on stdout."""
    try:
        sink.record(entry)
    except Exception as err:  # reported below by type name; the caller must never see it
        _write_failure(entry.component, clock, describe_error(err))


def report_lost_audit_rows(error: BaseException, lost: int) -> None:
    """Report on stdout that ``lost`` audit rows could not be written after being deferred.

    Stdout only: the sink is not called, since it is what failed. The line carries the
    failure's type name and the lost count, never a message, SQL or row data.

    Args:
        error: The failure that lost the rows.
        lost: How many rows were lost.
    """
    _, clock = _EMITTER.settings()
    _write_failure(Component.STORE, clock, {**describe_error(error), LOST_COUNT: lost})
