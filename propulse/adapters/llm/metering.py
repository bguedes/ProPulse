"""The gateway's cost meter: the pre-flight reservation and the ledger recording (AD-4).

Before a hosted request (Anthropic or an OpenAI-compatible endpoint),
:meth:`CostMeter.reserve` reads the month-to-date spend and, under one lock, refuses with
:class:`CostCapExceeded` when that spend plus the unrecorded entries plus the open
reservations plus the request's projection would exceed the cap; otherwise it reserves the
projection until the request is over, whatever its outcome. So two concurrent calls can never
both slip under the cap. The guarantee holds within the single serving process that owns the
store (AD-13): the lock and the reservations live in its memory, and a second process writing
to the ledger would need a store-level reservation. A ledger or clock that fails refuses the
call: the cap fails closed.

:meth:`CostMeter.record` appends one ledger entry per provider request that reported usage:
the actual cost for a hosted request, 0 for a local one. Under the same lock it releases the
request's reservation, so no concurrent check counts the same spend twice.
:meth:`CostMeter.record_estimate` records the projection, flagged ``estimated``, for a hosted
request that was sent but reported no usage. An entry the ledger cannot write is kept in
memory: its cost counts in every later check, each later record or reserve retries it, and
every failed write emits ``gateway.ledger_failed``.

A refusal is remembered for the cost meter (story 2.7): :meth:`CostMeter.reserve` raising
:class:`CostCapExceeded` marks its month blocked; a later successful reservation in that month,
or a new month, clears it. :meth:`CostMeter.blocked` answers it. The mark lives in memory and
resets at restart, which is also when a raised cap takes effect.
"""

import contextlib
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Final

from propulse import observability
from propulse.config.models import ModelRow
from propulse.config.pricing import Pricing
from propulse.domain.components import Component
from propulse.domain.cost import CostEntry, TokenUsage, actual_cost, month_of, project_cost
from propulse.domain.llm import LlmRole
from propulse.ports.cost import CostLedger
from propulse.ports.errors import CostCapExceeded, LlmUnavailable

LEDGER_FAILED_EVENT: Final = "gateway.ledger_failed"
LEDGER_UNREADABLE: Final = (
    "the cost ledger could not be read, so the monthly cap cannot be checked: nothing was sent"
)

type Now = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _report_unwritten(entry: CostEntry, err: Exception) -> None:
    """Emit ``gateway.ledger_failed`` for ``entry``; a failing emitter is not raised.

    The entry is already kept in memory, so its spend still counts against the cap: a broken
    emitter must not turn a recorded spend into an exception in the caller.
    """
    with contextlib.suppress(Exception):  # nowhere left to report it; the spend stays counted
        observability.emit(
            LEDGER_FAILED_EVENT,
            component=Component.GATEWAY,
            level="error",
            run_key=entry.run_key,
            cost_micro_eur=entry.cost_micro_eur,
            provider=entry.provider,
            model=entry.model,
            payload={"role": entry.role, **observability.describe_error(err)},
        )


class Reservation:
    """One hosted request's hold on the cap, released once."""

    def __init__(self, amount: int) -> None:
        """Hold ``amount`` micro-euros."""
        self.amount = amount
        self.held = True


class CostMeter:
    """Projects, reserves and records the spend of model requests."""

    def __init__(self, pricing: Pricing, ledger: CostLedger, *, now: Now = _utc_now) -> None:
        """Bind the meter to the pinned pricing and the ledger.

        Args:
            pricing: The validated pricing, cap included.
            ledger: Where entries are read and appended.
            now: The wall clock, timezone-aware; it decides the UTC month.
        """
        self._pricing = pricing
        self._ledger = ledger
        self._now = now
        self._lock = threading.Lock()
        self._reserved = 0
        self._unrecorded: list[CostEntry] = []
        self._blocked_month: str | None = None

    @property
    def reserved(self) -> int:
        """The micro-euros reserved by hosted requests in flight."""
        with self._lock:
            return self._reserved

    @property
    def unrecorded(self) -> tuple[CostEntry, ...]:
        """The entries the ledger could not write yet."""
        with self._lock:
            return tuple(self._unrecorded)

    def blocked(self, month: str | None = None) -> bool:
        """Whether a hosted call was refused in ``month`` and none was reserved since.

        Args:
            month: The UTC month, ``YYYY-MM``; the clock's current month when ``None``.

        Returns:
            ``True`` when the latest reservation attempt in ``month`` was refused by the cap.
        """
        chosen = month_of(self._now()) if month is None else month
        with self._lock:
            return self._blocked_month == chosen

    def project(self, row: ModelRow, input_tokens: int) -> int:
        """The upper bound of one request on ``row``: see :func:`project_cost`.

        Raises:
            PricingError: The row's model has no rates.
        """
        rates = self._pricing.rates(row.price_key)
        return project_cost(rates, self._pricing.eur_per_usd, input_tokens, row.max_output_tokens)

    @contextmanager
    def reserve(self, projection: int) -> Iterator[Reservation]:
        """Hold ``projection`` against the cap for the duration of the block.

        Args:
            projection: The request's upper bound, in micro-euros.

        Yields:
            The reservation, for :meth:`record` to release early.

        Raises:
            CostCapExceeded: Month-to-date plus unrecorded entries plus open reservations plus
                ``projection`` would exceed the cap; nothing is reserved.
            LlmUnavailable: The ledger or the clock failed (not transient); nothing is
                reserved.
        """
        with self._lock:
            try:
                self._flush()
                month = month_of(self._now())
                spent = self._ledger.month_to_date(month)
            except Exception as err:  # fail closed; only the type name is kept
                raise LlmUnavailable(f"{LEDGER_UNREADABLE} ({type(err).__name__})") from None
            pending = sum(e.cost_micro_eur for e in self._unrecorded if e.month == month)
            committed = spent + pending + self._reserved
            cap = self._pricing.cap_micro_eur
            if committed + projection > cap:
                self._blocked_month = month
                raise CostCapExceeded(month_to_date=committed, projection=projection, cap=cap)
            self._blocked_month = None
            self._reserved += projection
            reservation = Reservation(projection)
        try:
            yield reservation
        finally:
            with self._lock:
                self._release(reservation)

    def record(
        self,
        role: LlmRole,
        row: ModelRow,
        run_key: str | None,
        usage: TokenUsage,
        reservation: Reservation | None = None,
    ) -> int:
        """Append the entry of one provider request and release its reservation; never raises.

        Args:
            role: The role the call was made for.
            row: The row that was sent.
            run_key: The caller's run key, if any.
            usage: The response's usage.
            reservation: The request's reservation, for a hosted request.

        Returns:
            The request's actual cost in micro-euros: 0 for a local request.
        """
        cost = (
            0
            if row.provider.is_local
            else actual_cost(self._pricing.rates(row.price_key), self._pricing.eur_per_usd, usage)
        )
        entry = self._entry(role, row, run_key, usage.total_input_tokens, usage.output_tokens, cost)
        self._append(entry, reservation)
        return cost

    def record_estimate(
        self,
        role: LlmRole,
        row: ModelRow,
        run_key: str | None,
        reservation: Reservation,
        input_tokens: int,
    ) -> int:
        """Record a sent request that reported no usage at its projection; never raises.

        Args:
            role: The role the call was made for.
            row: The row that was sent.
            run_key: The caller's run key, if any.
            reservation: The request's reservation; its amount is the recorded cost.
            input_tokens: The counted input tokens.

        Returns:
            The recorded cost: the projection.
        """
        cost = reservation.amount
        entry = self._entry(
            role, row, run_key, input_tokens, row.max_output_tokens, cost, estimated=True
        )
        self._append(entry, reservation)
        return cost

    def _entry(
        self,
        role: LlmRole,
        row: ModelRow,
        run_key: str | None,
        input_tokens: int,
        output_tokens: int,
        cost: int,
        *,
        estimated: bool = False,
    ) -> CostEntry:
        now = self._stamp()
        return CostEntry(
            occurred_at=now,
            month=month_of(now),
            role=role.value,
            provider=row.provider.value,
            model=row.model,
            endpoint=row.endpoint,
            run_key=run_key,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_micro_eur=cost,
            estimated=estimated,
        )

    def _stamp(self) -> datetime:
        """The entry's time: the meter's clock, or the system UTC clock when it fails.

        The request was already sent, so its spend is recorded whatever the injected clock
        does; a failing clock still refuses every later reservation (the cap fails closed).
        """
        try:
            now = self._now()
            month_of(now)  # an unusable value is replaced too
        except Exception:  # never raised: the spend must still reach the ledger
            return _utc_now()
        return now

    def _append(self, entry: CostEntry, reservation: Reservation | None) -> None:
        """Write ``entry`` (or keep it) and release ``reservation``, under the lock."""
        with self._lock:
            self._flush()
            self._write(entry)
            if reservation is not None:
                self._release(reservation)

    def _flush(self) -> None:
        """Retry the unrecorded entries, in order; the lock is held."""
        pending, self._unrecorded = self._unrecorded, []
        for entry in pending:
            self._write(entry)

    def _write(self, entry: CostEntry) -> None:
        """Append ``entry``, or keep it for later and emit the failure; the lock is held."""
        try:
            self._ledger.record(entry)
        except Exception as err:  # any failure keeps the spend counted in memory
            self._unrecorded.append(entry)
            _report_unwritten(entry, err)

    def _release(self, reservation: Reservation) -> None:
        """Release ``reservation`` once; the lock is held."""
        if reservation.held:
            reservation.held = False
            self._reserved -= reservation.amount
