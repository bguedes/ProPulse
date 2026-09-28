"""The worker's sweep (epic-2 retro action A2): unscored Offers are scored again.

A cost-cap refusal waits for the next UTC month; a failed Offer is retried each sweep, up to
three failures a month; a criteria or CV change (``enqueue_stale``) clears both.
"""

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.offers import Offer
from propulse.domain.scoring import OfferScore
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.results import StageResult
from propulse.pipeline.scoring_worker import (
    MAX_FAILURES,
    PARKED_EVENT,
    REQUEUED_EVENT,
    STALE_SWEEP_S,
    WORKER_FAILED_EVENT,
    ScoringWorker,
)
from propulse.pipeline.stages.score import STORE_FAILED
from propulse.ports.errors import CriteriaMissing, StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import MemoryScores, new_score

TEXT = "Solution Architect, data and GenAI, Paris region."
SEPTEMBER = datetime(2026, 9, 30, 23, 0, tzinfo=UTC)
OCTOBER = datetime(2026, 10, 1, 0, 5, tzinfo=UTC)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Clocks:
    """A settable monotonic clock and wall clock."""

    def __init__(self) -> None:
        self.seconds = 0.0
        self.wall = SEPTEMBER

    def monotonic(self) -> float:
        return self.seconds

    def now(self) -> datetime:
        return self.wall


class Scripted:
    """Answers each Offer with the next status of its script; ``ok`` stores a Score."""

    def __init__(self, scores: MemoryScores, scripts: dict[UUID, list[str]]) -> None:
        self.scores = scores
        self.scripts = scripts
        self.seen: list[UUID] = []

    def __call__(self, offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        self.seen.append(offer.id)
        script = self.scripts[offer.id]
        status = script.pop(0) if len(script) > 1 else script[0]
        if status == "ok":
            stored = self.scores.add(new_score(offer.id, score=70 + len(self.seen)))
            return StageResult(status="ok", artifact=stored)
        if status == "no-criteria":
            raise CriteriaMissing()
        if status == "raise":
            raise RuntimeError("after a paid call")
        if status == "store":
            return StageResult(status="failed", reason=STORE_FAILED)
        return StageResult(status=status, reason=status)  # type: ignore[arg-type]


def _offer(offers: MemoryOffers, number: int) -> Offer:
    return (
        ManualOfferService(offers)
        .add(
            url=f"https://example.com/{number}",
            title=f"Architect {number}",
            company=f"Corp {number}",
            location=None,
            text=f"{TEXT} {number}",
        )
        .offer
    )


def _rig(
    *statuses: list[str],
) -> tuple[ScoringWorker, Scripted, Clocks, MemoryScores, list[Offer]]:
    offers = MemoryOffers()
    added = [_offer(offers, number) for number in range(1, len(statuses) + 1)]
    scores = MemoryScores(added)
    scorer = Scripted(
        scores, {offer.id: list(script) for offer, script in zip(added, statuses, strict=True)}
    )
    clocks = Clocks()
    worker = ScoringWorker(scorer, offers, scores, clock=clocks.monotonic, now=clocks.now)
    return worker, scorer, clocks, scores, added


def test_a_sweep_before_the_interval_in_the_same_month_does_nothing(sink: RecordingSink) -> None:
    worker, _, clocks, _, _ = _rig(["ok"])
    clocks.seconds = STALE_SWEEP_S - 1

    assert worker.sweep() == 0
    assert worker.pending() == 0
    assert sink.by_event(REQUEUED_EVENT) == []


def test_a_cap_refusal_waits_for_the_next_month(sink: RecordingSink) -> None:
    worker, scorer, clocks, _, [offer] = _rig(["degraded", "ok"])
    worker.enqueue_stale()
    worker.run_pending()
    assert scorer.seen == [offer.id]

    clocks.seconds = STALE_SWEEP_S  # an hourly sweep, still September: parked
    assert worker.sweep() == 0
    clocks.seconds = 2 * STALE_SWEEP_S
    assert worker.sweep() == 0

    clocks.seconds = 2 * STALE_SWEEP_S + 1  # not an hour later, but October
    clocks.wall = OCTOBER
    assert worker.sweep() == 1
    worker.run_pending()

    assert scorer.seen == [offer.id, offer.id]
    [event] = sink.by_event(REQUEUED_EVENT)
    assert event.payload == {"count": 1, "reason": "month_rollover"}


def test_a_failed_offer_is_retried_hourly_then_parked_after_three_failures(
    sink: RecordingSink,
) -> None:
    worker, scorer, clocks, _, [offer] = _rig(["failed"])
    worker.enqueue_stale()
    worker.run_pending()

    for hour in range(1, MAX_FAILURES):
        clocks.seconds = hour * STALE_SWEEP_S
        assert worker.sweep() == 1
        worker.run_pending()
    assert scorer.seen == [offer.id] * MAX_FAILURES

    clocks.seconds = MAX_FAILURES * STALE_SWEEP_S  # a fourth attempt would spend again
    assert worker.sweep() == 0

    [parked] = sink.by_event(PARKED_EVENT)
    assert parked.payload == {"reason": "max_failures", "month": "2026-09"}

    clocks.wall = OCTOBER  # a new month: a fresh budget of MAX_FAILURES attempts
    assert worker.sweep() == 1
    worker.run_pending()
    for hour in range(MAX_FAILURES + 1, 2 * MAX_FAILURES):
        clocks.seconds = hour * STALE_SWEEP_S
        assert worker.sweep() == 1
        worker.run_pending()
    clocks.seconds = 2 * MAX_FAILURES * STALE_SWEEP_S
    assert worker.sweep() == 0
    assert scorer.seen == [offer.id] * (2 * MAX_FAILURES)
    reasons = [entry.payload["reason"] for entry in sink.by_event(REQUEUED_EVENT)]
    assert reasons == ["periodic"] * (MAX_FAILURES - 1) + ["month_rollover"] + ["periodic"] * (
        MAX_FAILURES - 1
    )


def test_a_criteria_or_cv_change_releases_the_parked_offers() -> None:
    worker, scorer, clocks, _, [refused, failing] = _rig(["degraded"], ["failed"])
    worker.enqueue_stale()
    worker.run_pending()
    for hour in range(1, MAX_FAILURES):
        clocks.seconds = hour * STALE_SWEEP_S
        worker.sweep()
        worker.run_pending()
    clocks.seconds = MAX_FAILURES * STALE_SWEEP_S
    assert worker.sweep() == 0

    worker.enqueue_stale()  # what a criteria set or a CV confirm does

    assert worker.pending() == 2
    worker.run_pending()
    assert scorer.seen[-2:] == [refused.id, failing.id]

    # The park and the counts were cleared: the failing Offer, failed once more, is still
    # re-queued by the next hourly sweep of the same month.
    clocks.seconds = (MAX_FAILURES + 1) * STALE_SWEEP_S
    assert worker.sweep() == 1
    worker.run_pending()
    assert scorer.seen[-1] == failing.id


def test_a_success_clears_the_failure_count() -> None:
    worker, scorer, clocks, scores, [offer] = _rig(["failed", "failed", "ok", "failed"])
    worker.enqueue_stale()
    worker.run_pending()
    for hour in (1, 2):  # the third attempt succeeds
        clocks.seconds = hour * STALE_SWEEP_S
        worker.sweep()
        worker.run_pending()
    assert offer.id in scores.current([offer.id])

    scores.criteria_version += 1  # the Score is stale: it fails again from here on
    for hour in range(3, 3 + MAX_FAILURES):
        clocks.seconds = hour * STALE_SWEEP_S
        assert worker.sweep() == 1  # not parked early: the success reset the count
        worker.run_pending()
    clocks.seconds = (3 + MAX_FAILURES) * STALE_SWEEP_S
    assert worker.sweep() == 0
    assert len(scorer.seen) == 3 + MAX_FAILURES


def test_a_raise_counts_as_a_failure(sink: RecordingSink) -> None:
    worker, scorer, clocks, _, [offer] = _rig(["raise"])
    worker.enqueue_stale()
    worker.run_pending()
    for hour in range(1, MAX_FAILURES):
        clocks.seconds = hour * STALE_SWEEP_S
        worker.sweep()
        worker.run_pending()

    clocks.seconds = MAX_FAILURES * STALE_SWEEP_S
    assert worker.sweep() == 0
    assert scorer.seen == [offer.id] * MAX_FAILURES
    assert [entry.payload["reason"] for entry in sink.by_event(PARKED_EVENT)] == ["max_failures"]


def test_a_store_failure_is_not_counted(sink: RecordingSink) -> None:
    worker, scorer, clocks, _, [offer] = _rig(["store"])
    worker.enqueue_stale()
    worker.run_pending()
    for hour in range(1, MAX_FAILURES + 2):
        clocks.seconds = hour * STALE_SWEEP_S
        assert worker.sweep() == 1
        worker.run_pending()

    assert scorer.seen == [offer.id] * (MAX_FAILURES + 2)
    assert sink.by_event(PARKED_EVENT) == []


def test_a_missing_precondition_parks_until_the_inputs_change(sink: RecordingSink) -> None:
    worker, scorer, clocks, _, [offer] = _rig(["no-criteria", "ok"])
    worker.enqueue_stale()
    worker.run_pending()
    [parked] = sink.by_event(PARKED_EVENT)
    assert parked.payload["reason"] == "precondition"

    clocks.seconds = STALE_SWEEP_S  # no warning flood: the hourly sweep skips it
    assert worker.sweep() == 0

    worker.enqueue_stale()  # criteria set
    worker.run_pending()
    assert scorer.seen == [offer.id, offer.id]


def test_a_failing_store_read_is_reported_and_the_sweep_goes_on(sink: RecordingSink) -> None:
    worker, _, clocks, scores, _ = _rig(["ok"])

    def broken() -> list[UUID]:
        raise StoreUnavailable("down")

    scores.stale_or_unscored = broken  # type: ignore[method-assign]
    clocks.seconds = STALE_SWEEP_S

    assert worker.sweep() == 0
    assert sink.events()[-1:] == [WORKER_FAILED_EVENT]


def test_the_loop_sweeps_when_due(sink: RecordingSink) -> None:
    offers = MemoryOffers()
    offer = _offer(offers, 1)
    scores = MemoryScores([offer])
    scored = threading.Event()
    calls: list[str] = []

    def score(item: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        calls.append("x")
        if len(calls) == 1:
            return StageResult(status="failed", reason="transient")
        scored.set()
        return StageResult(status="ok", artifact=scores.add(new_score(item.id, score=70)))

    worker = ScoringWorker(
        score, offers, scores, queue_poll_s=0.01, sweep_s=0.05, now=lambda: SEPTEMBER
    )
    worker.start()
    try:
        assert scored.wait(5.0), "the loop never swept the failed Offer back"
    finally:
        worker.stop()

    assert len(calls) == 2
    assert [entry.payload for entry in sink.by_event(REQUEUED_EVENT)] == [
        {"count": 1, "reason": "periodic"}
    ]


def test_a_sweep_that_raises_never_kills_the_thread(sink: RecordingSink) -> None:
    offers = MemoryOffers()
    offer = _offer(offers, 1)
    scores = MemoryScores([offer])
    reads = iter([SEPTEMBER])
    broke = threading.Event()

    def wall() -> datetime:  # the first read builds the worker, the next ones break
        moment = next(reads, None)
        if moment is None:
            broke.set()
            raise ValueError("the clock is gone")
        return moment

    worker = ScoringWorker(
        lambda item, **_: StageResult(status="ok"), offers, scores, queue_poll_s=0.01, now=wall
    )
    worker.start()
    try:
        assert broke.wait(5.0)
        worker.enqueue(offer)  # the thread is still alive and takes new work
        deadline = threading.Event()
        deadline.wait(0.2)
        assert worker.pending() == 0
    finally:
        worker.stop()

    assert WORKER_FAILED_EVENT in sink.events()
