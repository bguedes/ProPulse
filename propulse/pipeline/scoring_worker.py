"""The background Scorer: one in-process worker scoring stored Offers one at a time (story 2.4).

A new Offer is enqueued by the adder, which returns at once. At start, after each ``criteria
set`` and after each confirmed CV import, every Offer that is unscored or stale (its current
Score was computed with an older criteria or CV version) is enqueued, in the order it was
stored. Offers are scored in queue order; an Offer already waiting is not queued twice.

Once it holds an Offer, the worker waits, polling every :data:`GATE_POLL_S` seconds, until the
first-run gate is green, so no model is called while a precondition fails; with nothing queued
it never reads the gate. ``stop`` ends the
thread after its current Offer, whatever is still queued; a thread that outlives the join is
reported as ``offer.score_worker_stop_timeout``.

Nothing the worker meets is raised to the adder: a missing precondition is emitted as
``offer.score_skipped``, any other error as ``offer.score_worker_failed``, by type name only.
The stage emits its own outcomes.
"""

import queue
import threading
from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.offers import Offer
from propulse.domain.scoring import OfferScore
from propulse.pipeline.results import StageResult
from propulse.ports.errors import CriteriaMissing, NoCvImported
from propulse.ports.offers import OfferRepository
from propulse.ports.scoring import ScoreRepository

SKIPPED_EVENT: Final = "offer.score_skipped"
WORKER_FAILED_EVENT: Final = "offer.score_worker_failed"
STOP_TIMEOUT_EVENT: Final = "offer.score_worker_stop_timeout"
STOP_TIMEOUT_S: Final = 5.0
GATE_POLL_S: Final = 15.0
QUEUE_POLL_S: Final = 0.5

type Scorer = Callable[[Offer], StageResult[OfferScore]]
type Ready = Callable[[], bool]


def _always() -> bool:
    return True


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
    ) -> None:
        """Wire the worker.

        Args:
            score: Scores one Offer (the stage's ``run``, not forced).
            offers: The Offer store, to read each queued Offer.
            scores: The Scores, to find the Offers unscored or stale.
            gate_poll_s: How long to wait between two looks at a red gate, in seconds.
            queue_poll_s: How long to wait for a queued Offer before looking at ``stop``.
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

    def start(self, ready: Ready = _always) -> None:
        """Enqueue every unscored or stale Offer, then start the thread.

        Args:
            ready: Whether the first-run gate is green; the worker waits while it is not.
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
        """Queue every unscored or stale Offer, in stored order; a failure is emitted."""
        try:
            waiting = self._scores.stale_or_unscored()
        except Exception as err:  # reported by type name; the caller must not see it
            self._report(WORKER_FAILED_EVENT, None, err)
            return
        for offer_id in waiting:
            self._put(offer_id)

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
        """How many Offers wait: those queued, and one held while the gate is red."""
        return self._queue.qsize() + (1 if self._held else 0)

    def _put(self, offer_id: UUID) -> None:
        with self._lock:
            if offer_id in self._waiting:
                return
            self._waiting.add(offer_id)
        self._queue.put(offer_id)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                offer_id = self._queue.get(timeout=self._queue_poll_s)
            except queue.Empty:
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
                self._score(offer)
        except (CriteriaMissing, NoCvImported) as err:
            self._report(SKIPPED_EVENT, offer_id, err, level="warning")
        except Exception as err:  # the worker must outlive any one Offer
            self._report(WORKER_FAILED_EVENT, offer_id, err)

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
            payload=observability.describe_error(error),
        )
