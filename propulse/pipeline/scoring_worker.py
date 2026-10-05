"""The background Scorer: one in-process worker scoring stored Offers one at a time (story 2.4).

A new Offer is enqueued by the adder, which returns at once. At start, after each ``criteria
set`` and after each confirmed CV import, every Offer that is unscored or stale (its current
Score was computed with an older criteria or CV version) is enqueued, in the order it was
stored. Offers are scored in queue order; an Offer already waiting is not queued twice.

Once it holds an Offer, the worker waits, polling every :data:`GATE_POLL_S` seconds, until its
readiness holds (the checks the Scorer's model needs, retro A4), so no model is called while one
fails; with nothing queued
it never reads the gate. ``stop`` ends the
thread after its current Offer, whatever is still queued; a thread that outlives the join is
reported as ``offer.score_worker_stop_timeout``.

Scoring that ends ``degraded`` (the monthly cost cap refused a hosted call) or ``failed`` (a
transient model error) writes no Score, so the Offer is unscored again. The loop sweeps for
such Offers (:meth:`ScoringWorker.sweep`) every :data:`STALE_SWEEP_S` seconds and as soon as the
UTC month changes. An Offer refused by the cap is parked for its month: hourly sweeps skip it (a
refused call would only be refused again) until the first sweep of the next month re-queues it.
A ``failed`` Offer, or one whose scoring raised, is re-queued by the next sweep up to
:data:`MAX_FAILURES` failures, then parked likewise; a failure to write the Score (the store,
not the model) is not counted. An Offer skipped for a missing precondition (no criteria, no CV)
is parked too. The first sweep of a new UTC month releases every park, whatever its reason.
A success clears the count. ``enqueue_stale`` (start, a criteria or CV change)
clears the park and every count, since the inputs changed: the limit holds per process and per
input version within a UTC month, so a systematically failing Offer on a hosted role spends at
most :data:`MAX_FAILURES` calls between two such events. Each parking emits
``offer.score_parked`` with its reason and the UTC month of the park, read from the wall clock
at that moment. :meth:`ScoringWorker.parked` answers, from any thread, which Offers are parked
this month, why, and when each will be tried again; one parked in an earlier month is left out
(the next sweep releases it, so it reads as queued).
A sweep that queues anything emits ``offer.score_requeued`` with the count and the reason.

An Offer with too little text to score (quick fix QF-2) comes back ``skipped`` without a model
call: nothing is counted or parked, and no sweep queues it again, since
``stale_or_unscored`` leaves it out; a hydration (``enqueue``) brings it back with its text.

After an ``ok`` or ``skipped`` result, the optional ``on_scored`` hook receives the Offer and its
result (story 8.3b hands it to the resolution worker, which may resolve a thin Offer). It runs
isolated: whatever it raises is emitted as ``offer.score_hook_failed`` and never touches
scoring, its failure counts or its parks.

Nothing the worker meets is raised to the adder: a missing precondition is emitted as
``offer.score_skipped`` with the reason ``missing_precondition`` (the stage emits the same
event with ``insufficient_text``; see :data:`propulse.pipeline.stages.score.SKIPPED_EVENT`),
any other error as ``offer.score_worker_failed``, by type name only.
The stage emits its own outcomes.
"""

import queue
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.cost import month_of
from propulse.domain.offers import MAX_SCORE_FAILURES, Offer, Paused, PauseReason
from propulse.domain.scoring import OfferScore
from propulse.pipeline.results import ScoreResult, ScoreStatus
from propulse.pipeline.stages.score import (
    SKIPPED_EVENT,
    SKIPPED_MISSING_PRECONDITION,
    STORE_FAILED,
)
from propulse.ports.errors import CriteriaMissing, NoCvImported
from propulse.ports.offers import OfferRepository
from propulse.ports.scoring import ScoreRepository

WORKER_FAILED_EVENT: Final = "offer.score_worker_failed"
STOP_TIMEOUT_EVENT: Final = "offer.score_worker_stop_timeout"
REQUEUED_EVENT: Final = "offer.score_requeued"
PARKED_EVENT: Final = "offer.score_parked"
HOOK_FAILED_EVENT: Final = "offer.score_hook_failed"
HANDED_OVER: Final[frozenset[ScoreStatus]] = frozenset({"ok", "skipped"})
"""The results ``on_scored`` receives: a Score, or a thin Offer the Scorer skipped (QF-2)."""
STOP_TIMEOUT_S: Final = 5.0
GATE_POLL_S: Final = 15.0
QUEUE_POLL_S: Final = 0.5
STALE_SWEEP_S: Final = 3600.0
MAX_FAILURES: Final = MAX_SCORE_FAILURES

type Scorer = Callable[[Offer], ScoreResult[OfferScore]]
type OnScored = Callable[[Offer, ScoreResult[OfferScore]], object]
type Ready = Callable[[], bool]
type Monotonic = Callable[[], float]
type WallClock = Callable[[], datetime]


def _always() -> bool:
    return True


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ScoringWorker:
    """A FIFO queue of Offer ids and the one thread that drains it."""

    def __init__(
        self,
        score: Scorer,
        offers: OfferRepository,
        scores: ScoreRepository,
        *,
        gate_poll_s: float = GATE_POLL_S,
        queue_poll_s: float = QUEUE_POLL_S,
        sweep_s: float = STALE_SWEEP_S,
        clock: Monotonic = time.monotonic,
        now: WallClock = _utc_now,
        on_scored: OnScored | None = None,
    ) -> None:
        """Wire the worker.

        Args:
            score: Scores one Offer (the stage's ``run``, not forced).
            offers: The Offer store, to read each queued Offer.
            scores: The Scores, to find the Offers unscored or stale.
            gate_poll_s: How long to wait between two looks at a red gate, in seconds.
            queue_poll_s: How long to wait for a queued Offer before looking at ``stop``.
            sweep_s: How often the loop sweeps for unscored Offers, in seconds.
            clock: A monotonic clock, in seconds; it times the sweeps.
            now: The wall clock, timezone-aware; its UTC month releases the parked Offers.
            on_scored: Called with the Offer and its result after each ``ok`` or ``skipped``
                result; what it raises is emitted, never propagated.
        """
        self._score = score
        self._offers = offers
        self._scores = scores
        self._gate_poll_s = gate_poll_s
        self._queue_poll_s = queue_poll_s
        self._queue: queue.Queue[UUID] = queue.Queue()
        self._waiting: set[UUID] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._ready: Ready = _always
        self._thread: threading.Thread | None = None
        self._held = False
        self._sweep_s = sweep_s
        self._clock = clock
        self._now = now
        self._parked: Mapping[UUID, tuple[PauseReason, str]] = MappingProxyType({})
        self._failures: dict[UUID, int] = {}
        self._last_sweep = clock()
        self._month = month_of(now())
        self._on_scored = on_scored

    def start(self, ready: Ready = _always) -> None:
        """Enqueue every unscored or stale Offer, then start the thread.

        Args:
            ready: Whether the Scorer may call its model; the worker waits while it may not.
        """
        self._ready = ready
        self._stop.clear()
        self.enqueue_stale()
        thread = threading.Thread(target=self._loop, name="propulse-scorer", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self, timeout_s: float = STOP_TIMEOUT_S) -> None:
        """End the thread after its current Offer, whatever is queued; wait up to ``timeout_s``.

        A thread still running after the wait is reported, never raised.
        """
        thread, self._thread = self._thread, None
        self._stop.set()
        if thread is None:
            return
        thread.join(timeout_s)
        if thread.is_alive():
            observability.emit(
                STOP_TIMEOUT_EVENT,
                component=Component.SCORER,
                level="warning",
                status="still_running",
                payload={"timeout_s": timeout_s},
            )

    def enqueue(self, offer: Offer) -> None:
        """Queue ``offer`` for scoring; never raises."""
        self._put(offer.id)

    def enqueue_stale(self) -> None:
        """Queue every unscored or stale Offer, in stored order; a failure is emitted.

        The inputs changed (start, criteria, CV), so the park and the failure counts are cleared.
        """
        with self._lock:
            self._parked = MappingProxyType({})
            self._failures = {}
        try:
            waiting = self._scores.stale_or_unscored()
        except Exception as err:  # reported by type name; the caller must not see it
            self._report(WORKER_FAILED_EVENT, None, err)
            return
        for offer_id in waiting:
            self._put(offer_id)

    def sweep(self) -> int:
        """Queue the unscored or stale Offers if a sweep is due; the worker's own thread calls it.

        Only the loop thread (or a test driving a stopped worker) may call it: the due check and
        the sweep's bookkeeping are not guarded against a concurrent caller.

        A sweep is due when ``sweep_s`` has passed since the last one, or when the UTC month
        changed; a new month also releases every parked Offer, whatever its reason. A failure
        is emitted, never raised.

        Returns:
            How many Offers the sweep queued; 0 when none was due.
        """
        month = month_of(self._now())
        rollover = month != self._month
        if not rollover and self._clock() - self._last_sweep < self._sweep_s:
            return 0
        self._last_sweep = self._clock()
        with self._lock:
            self._month = month
            if rollover:
                self._parked = MappingProxyType({})
                self._failures = {}
            parked = self._parked
        try:
            waiting = self._scores.stale_or_unscored()
        except Exception as err:  # reported by type name; the loop must go on
            self._report(WORKER_FAILED_EVENT, None, err)
            return 0
        queued = sum(1 for offer_id in waiting if offer_id not in parked and self._put(offer_id))
        if queued:
            observability.emit(
                REQUEUED_EVENT,
                component=Component.SCORER,
                status="queued",
                payload={"count": queued, "reason": "month_rollover" if rollover else "periodic"},
            )
        return queued

    def run_pending(self) -> int:
        """Score every queued Offer in this thread, until the queue is empty; for tests.

        Returns:
            How many Offers were taken from the queue.
        """
        done = 0
        while True:
            try:
                offer_id = self._queue.get_nowait()
            except queue.Empty:
                return done
            self._process(offer_id)
            done += 1

    def pending(self) -> int:
        """How many Offers wait: those queued, and one held while not ready."""
        return self._queue.qsize() + (1 if self._held else 0)

    def parked(self) -> Mapping[UUID, Paused]:
        """The Offers parked this UTC month, each with why and when it is tried again; thread-safe.

        An Offer parked in an earlier month is left out: the next sweep releases it.

        Returns:
            An immutable snapshot; empty when nothing is parked.
        """
        current = month_of(self._now())
        with self._lock:
            parked = self._parked
        return MappingProxyType(
            {
                offer_id: Paused.of(reason, month)
                for offer_id, (reason, month) in parked.items()
                if month >= current
            }
        )

    def failed(self, offer_id: UUID) -> bool:
        """Whether the Offer's last scoring this month failed and it is not parked; thread-safe.

        Story 9.1: the detail's generation readiness says ``scoring_failed`` rather than
        ``scoring`` while the next sweep has yet to try it again.
        """
        with self._lock:
            return offer_id in self._failures and offer_id not in self._parked

    def _put(self, offer_id: UUID) -> bool:
        with self._lock:
            if offer_id in self._waiting:
                return False
            self._waiting.add(offer_id)
        self._queue.put(offer_id)
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                offer_id = self._queue.get(timeout=self._queue_poll_s)
            except queue.Empty:
                self._sweep_safely()
                continue  # the gate is read only when an Offer is waiting
            self._held = True
            try:
                while not self._stop.is_set() and not self._gate_green():
                    self._stop.wait(self._gate_poll_s)
                if self._stop.is_set():  # stopped while waiting: the Offer stays unscored
                    return
                self._process(offer_id)
            finally:
                self._held = False

    def _sweep_safely(self) -> None:
        try:
            self.sweep()
        except Exception as err:  # the thread must outlive any sweep
            self._report(WORKER_FAILED_EVENT, None, err)

    def _gate_green(self) -> bool:
        try:
            return self._ready()
        except Exception:  # a failing check is a red gate; the gate reports its own failures
            return False

    def _process(self, offer_id: UUID) -> None:
        with self._lock:
            self._waiting.discard(offer_id)
        try:
            offer = self._offers.get(offer_id)
            if offer is not None:
                result = self._score(offer)
                self._settle(offer_id, result.status, result.reason)
                if result.status in HANDED_OVER:
                    self._hand_over(offer, result)
        except (CriteriaMissing, NoCvImported) as err:
            self._report(SKIPPED_EVENT, offer_id, err, level="warning")
            self._park(offer_id, "precondition")
        except Exception as err:  # the worker must outlive any one Offer
            self._report(WORKER_FAILED_EVENT, offer_id, err)
            self._settle(offer_id, "failed", None)  # a raise may follow a paid call: count it

    def _hand_over(self, offer: Offer, result: ScoreResult[OfferScore]) -> None:
        """Call ``on_scored``; whatever it raises is emitted and goes no further."""
        if self._on_scored is None:
            return
        try:
            self._on_scored(offer, result)
        except Exception as err:  # the hook must never affect scoring
            self._report(HOOK_FAILED_EVENT, offer.id, err)

    def _settle(self, offer_id: UUID, status: ScoreStatus, reason: str | None) -> None:
        """Count a failure, park a cap refusal or an Offer failed ``MAX_FAILURES`` times."""
        match status:
            case "ok" | "skipped":  # a skip called no model: nothing to count
                with self._lock:
                    self._failures = {k: v for k, v in self._failures.items() if k != offer_id}
            case "degraded":
                self._park(offer_id, "cost_cap")
            case "failed":
                if reason == STORE_FAILED:  # the store, not the model: no call to limit
                    return
                with self._lock:
                    count = self._failures.get(offer_id, 0) + 1
                    self._failures = {**self._failures, offer_id: count}
                if count >= MAX_FAILURES:
                    self._park(offer_id, "max_failures")

    def _park(self, offer_id: UUID, reason: PauseReason) -> None:
        """Skip ``offer_id`` in sweeps until the month changes or ``enqueue_stale`` runs."""
        month = month_of(self._now())
        with self._lock:
            self._parked = MappingProxyType({**self._parked, offer_id: (reason, month)})
        observability.emit(
            PARKED_EVENT,
            component=Component.SCORER,
            level="warning",
            offer_id=offer_id,
            status="parked",
            payload={"reason": reason, "month": month},
        )

    @staticmethod
    def _report(
        event: str, offer_id: UUID | None, error: BaseException, *, level: str = "error"
    ) -> None:
        observability.emit(
            event,
            component=Component.SCORER,
            level="warning" if level == "warning" else "error",
            offer_id=offer_id,
            status="skipped" if event == SKIPPED_EVENT else "failed",
            payload=(
                {"reason": SKIPPED_MISSING_PRECONDITION, **observability.describe_error(error)}
                if event == SKIPPED_EVENT
                else observability.describe_error(error)
            ),
        )
