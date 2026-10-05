"""The background Scorer, the scoring service the API uses, and the adder's hand-over."""

import threading
import time
from collections.abc import Iterator

import pytest

from propulse import observability
from propulse.domain.offers import Offer
from propulse.domain.scoring import OfferScore
from propulse.pipeline.manual_offer import ENQUEUE_FAILED_EVENT, ManualOfferService
from propulse.pipeline.offer_scoring import CRITERIA_SET_EVENT, OfferScoring, parse_criteria
from propulse.pipeline.results import StageResult
from propulse.pipeline.scoring_worker import (
    SKIPPED_EVENT,
    STOP_TIMEOUT_EVENT,
    WORKER_FAILED_EVENT,
    ScoringWorker,
)
from propulse.ports.errors import CriteriaInvalid, CriteriaMissing, NoCvImported, StoreError
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import (
    CRITERIA,
    NOW,
    MemoryCriteria,
    MemoryScores,
    new_score,
)

TEXT = "We are hiring a Solution Architect."


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Scorer:
    """Records the Offers scored; stores a Score for each, or raises ``error``."""

    def __init__(self, scores: MemoryScores, error: Exception | None = None) -> None:
        self.scores = scores
        self.error = error
        self.seen: list[int] = []
        self.forced: list[bool] = []
        self.done = threading.Event()

    def __call__(self, offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        self.seen.append(offer.display_no)
        self.forced.append(force)
        self.done.set()
        if self.error is not None:
            raise self.error
        stored = self.scores.add(new_score(offer.id, score=40 + 10 * offer.display_no, text=offer))
        return StageResult(status="ok", artifact=stored)


def _add(offers: MemoryOffers, number: int, service: ManualOfferService | None = None) -> Offer:
    adder = service or ManualOfferService(offers)
    return adder.add(
        url=f"https://example.com/{number}",
        title=f"Architect {number}",
        company="Corp",
        location=None,
        text=TEXT,
    ).offer


def _rig(
    error: Exception | None = None,
) -> tuple[MemoryOffers, MemoryScores, Scorer, ScoringWorker]:
    offers = MemoryOffers()
    scores = MemoryScores()
    scorer = Scorer(scores, error)
    return offers, scores, scorer, ScoringWorker(scorer, offers, scores)


def test_new_offers_are_scored_in_the_order_they_were_stored(sink: RecordingSink) -> None:
    offers, _, scorer, worker = _rig()
    service = ManualOfferService(offers, on_created=worker.enqueue)
    for number in (1, 2, 3):
        _add(offers, number, service)

    assert worker.run_pending() == 3
    assert scorer.seen == [1, 2, 3]
    assert scorer.forced == [False, False, False]


def test_a_duplicate_add_is_not_queued_and_a_waiting_offer_is_queued_once(
    sink: RecordingSink,
) -> None:
    offers, _, scorer, worker = _rig()
    service = ManualOfferService(offers, on_created=worker.enqueue)
    first = _add(offers, 1, service)
    _add(offers, 1, service)  # a duplicate: nothing created
    worker.enqueue(first)

    assert worker.run_pending() == 1
    assert scorer.seen == [1]


def test_the_unscored_and_stale_offers_are_queued_once(sink: RecordingSink) -> None:
    offers, scores, scorer, worker = _rig()
    items = [_add(offers, number) for number in (1, 2, 3, 4)]
    scores.offers = items
    scores.add(new_score(items[1].id))  # current: versions 1 and 1
    scores.add(new_score(items[2].id))
    scores.add(new_score(items[3].id))
    scores.criteria_version = 1
    scores.cv_version = 2  # a CV import made 2, 3 and 4 stale

    worker.enqueue_stale()
    worker.enqueue_stale()  # no duplicates

    assert worker.pending() == 4
    assert worker.run_pending() == 4
    assert scorer.seen == [1, 2, 3, 4]


@pytest.mark.parametrize("error", [CriteriaMissing(), NoCvImported("no CV")])
def test_a_missing_precondition_is_skipped_and_emitted(
    sink: RecordingSink, error: Exception
) -> None:
    offers, _, _, worker = _rig(error)
    worker.enqueue(_add(offers, 1))

    worker.run_pending()

    [entry] = sink.by_event(SKIPPED_EVENT)
    assert (entry.level, entry.status) == ("warning", "skipped")
    assert entry.payload == {
        "reason": "missing_precondition",  # the stage's skip says insufficient_text
        "error_type": type(error).__name__,
    }


def test_any_other_error_is_emitted_and_the_worker_goes_on(sink: RecordingSink) -> None:
    offers, _, scorer, worker = _rig(RuntimeError("boom with secret"))
    worker.enqueue(_add(offers, 1))
    worker.enqueue(_add(offers, 2))

    assert worker.run_pending() == 2

    assert scorer.seen == [1, 2]
    entries = sink.by_event(WORKER_FAILED_EVENT)
    assert [entry.payload for entry in entries] == [{"error_type": "RuntimeError"}] * 2
    assert "secret" not in sink.dumps()


def test_an_unreadable_store_at_start_is_emitted(sink: RecordingSink) -> None:
    offers, scores, _, worker = _rig()

    def broken() -> list[object]:
        raise StoreError("SELECT secret")

    scores.stale_or_unscored = broken  # type: ignore[method-assign,assignment]

    worker.enqueue_stale()

    assert sink.by_event(WORKER_FAILED_EVENT)[0].payload == {"error_type": "StoreError"}


def test_stop_does_not_wait_behind_the_backlog(sink: RecordingSink) -> None:
    offers, _, scorer, worker = _rig()
    release = threading.Event()
    real = scorer.__call__

    def slow(offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        result = real(offer, force=force)
        release.wait(5)
        return result

    worker = ScoringWorker(slow, offers, worker._scores, queue_poll_s=0.01)
    worker.start()
    for number in (1, 2, 3):
        worker.enqueue(_add(offers, number))
    assert scorer.done.wait(5)

    stopper = threading.Thread(target=worker.stop, kwargs={"timeout_s": 5})
    stopper.start()
    release.set()
    stopper.join(5)

    assert scorer.seen == [1]
    assert worker.pending() == 2
    assert sink.by_event(STOP_TIMEOUT_EVENT) == []


def test_a_thread_outliving_the_join_is_reported(sink: RecordingSink) -> None:
    offers, _, scorer, _ = _rig()
    release = threading.Event()

    def stuck(offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        scorer.done.set()
        release.wait(5)
        return StageResult(status="failed")

    worker = ScoringWorker(stuck, offers, MemoryScores(), queue_poll_s=0.01)
    worker.start()
    worker.enqueue(_add(offers, 1))
    assert scorer.done.wait(5)

    worker.stop(timeout_s=0.05)
    release.set()

    [entry] = sink.by_event(STOP_TIMEOUT_EVENT)
    assert (entry.level, entry.status) == ("warning", "still_running")


def test_the_worker_waits_while_the_gate_is_red(sink: RecordingSink) -> None:
    offers, _, scorer, worker = _rig()
    worker = ScoringWorker(scorer, offers, worker._scores, gate_poll_s=0.01, queue_poll_s=0.01)
    green = threading.Event()
    looks: list[bool] = []

    def ready() -> bool:
        looks.append(green.is_set())
        if len(looks) == 3:
            raise RuntimeError("probe broke")  # a failing check counts as red
        return green.is_set()

    worker.start(ready)
    try:
        worker.enqueue(_add(offers, 1))
        deadline = time.monotonic() + 5
        while len(looks) < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert scorer.seen == []
        assert worker.pending() == 1
        green.set()
        assert scorer.done.wait(5)
    finally:
        worker.stop()

    assert scorer.seen == [1]


def test_an_idle_worker_never_reads_the_gate(sink: RecordingSink) -> None:
    offers, _, scorer, worker = _rig()
    worker = ScoringWorker(scorer, offers, worker._scores, gate_poll_s=0.01, queue_poll_s=0.01)
    looks: list[bool] = []

    def ready() -> bool:
        looks.append(True)
        return True

    worker.start(ready)
    try:
        time.sleep(0.1)
        assert looks == []
        worker.enqueue(_add(offers, 1))
        assert scorer.done.wait(5)
    finally:
        worker.stop()

    assert looks == [True]


def test_the_thread_scores_in_the_background_and_stops(sink: RecordingSink) -> None:
    offers, _, scorer, worker = _rig()
    worker.start()
    try:
        worker.enqueue(_add(offers, 1))
        assert scorer.done.wait(5)
    finally:
        worker.stop()
    worker.stop()  # a second stop is harmless

    assert scorer.seen == [1]


def test_an_adder_never_sees_the_hand_over_fail(sink: RecordingSink) -> None:
    def refuse(offer: Offer) -> None:
        raise RuntimeError("queue gone")

    offers = MemoryOffers()
    outcome = ManualOfferService(offers, on_created=refuse).add(
        url="https://example.com/1", title="A", company="C", location=None, text=TEXT
    )

    assert outcome.created
    assert sink.by_event(ENQUEUE_FAILED_EVENT)[0].payload == {"error_type": "RuntimeError"}


# --------------------------------------------------------------------------- OfferScoring


def _service(threshold: int = 50) -> tuple[MemoryOffers, MemoryCriteria, list[str], OfferScoring]:
    offers = MemoryOffers()
    scores = MemoryScores()
    criteria = MemoryCriteria()
    calls: list[str] = []
    service = OfferScoring(
        offers,
        scores,
        criteria,
        Scorer(scores),
        threshold=threshold,
        clock=lambda: NOW,
        on_criteria=lambda: calls.append("queued"),
    )
    return offers, criteria, calls, service


def test_the_queue_keeps_the_unscored_and_those_at_the_threshold(sink: RecordingSink) -> None:
    offers, _, _, service = _service(threshold=55)
    items = [_add(offers, number) for number in (1, 2, 3)]
    service.score(items[0])  # 50: below
    service.score(items[2])  # 70

    queued, hidden = service.queue()
    everything, none_hidden = service.queue(include_all=True)

    assert [(dto.display_no, dto.score) for dto in queued] == [(3, 70), (2, None)]
    assert (hidden, none_hidden) == (1, 0)
    assert [dto.display_no for dto in everything] == [3, 1, 2]
    assert all(not dto.is_aging for dto in everything)


def test_score_returns_the_result_and_the_described_offer(sink: RecordingSink) -> None:
    offers, _, _, service = _service()
    item = _add(offers, 3)

    result, dto = service.score(item, force=True)

    assert result.status == "ok"
    assert (dto.score, dto.score_band, dto.target_language) == (50, "low", "en")
    assert service.describe(item) == dto


def test_criteria_are_stored_as_versions_and_queue_the_unscored(sink: RecordingSink) -> None:
    _, criteria, calls, service = _service()
    with pytest.raises(CriteriaMissing):
        service.current_criteria()

    first = service.set_criteria(CRITERIA.model_dump(mode="json"))
    second = service.set_criteria({"working_languages": ["en"], "seniority": "lead"})

    assert (first.current.version, second.current.version) == (1, 2)
    assert first.created and second.created
    assert service.current_criteria() == second.current
    assert calls == ["queued", "queued"]
    assert [entry.payload for entry in sink.by_event(CRITERIA_SET_EVENT)] == [
        {"version": 1},
        {"version": 2},
    ]


def test_unchanged_criteria_store_nothing_and_queue_nothing(sink: RecordingSink) -> None:
    _, criteria, calls, service = _service()
    first = service.set_criteria(CRITERIA.model_dump(mode="json"))

    again = service.set_criteria(CRITERIA.model_dump(mode="json"))

    assert again == (first.current, False)
    assert len(criteria.versions) == 1
    assert calls == ["queued"]
    assert [entry.status for entry in sink.by_event(CRITERIA_SET_EVENT)] == [
        "created",
        "unchanged",
    ]


@pytest.mark.parametrize(
    ("raw", "field", "reason"),
    [
        (
            {"working_languages": ["en"], "seniority": "s", "salary": 9},
            "salary",
            "is not a criteria",
        ),
        ({"working_languages": ["en"]}, "seniority", "is required"),
        ({"working_languages": ["english"], "seniority": "s"}, "working_languages", "pattern"),
        (["en"], "criteria", "must be a table"),
    ],
)
def test_invalid_criteria_name_the_field_and_store_nothing(
    sink: RecordingSink, raw: object, field: str, reason: str
) -> None:
    _, criteria, calls, service = _service()

    with pytest.raises(CriteriaInvalid, match=reason) as raised:
        service.set_criteria(raw)

    assert raised.value.field == field
    assert str(raised.value).startswith(f"{field}: ")
    assert criteria.versions == [] and calls == []


def test_parse_criteria_never_echoes_a_value() -> None:
    with pytest.raises(CriteriaInvalid) as raised:
        parse_criteria({"working_languages": ["SECRETVALUE"], "seniority": "s"})

    assert "SECRETVALUE" not in str(raised.value)
