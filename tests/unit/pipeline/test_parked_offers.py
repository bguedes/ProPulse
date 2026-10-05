"""A paused Offer says why, and when it will be tried again (epic-2 review J5 / D4).

The worker exposes its parked set (:meth:`ScoringWorker.parked`); ``OfferScoring`` reads it
through an injected lookup and puts ``paused`` on an unscored Offer only.
"""

from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Any, get_args
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from propulse import observability
from propulse.api.app import create_app
from propulse.domain.cost import next_month_start
from propulse.domain.offers import Offer, OfferDTO, Paused, PauseReason
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.scoring import OfferScore, describe
from propulse.observability.projection import PAUSE_REASONS, describe_pause
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.pipeline.results import StageResult
from propulse.pipeline.scoring_worker import (
    MAX_FAILURES,
    PARKED_EVENT,
    STALE_SWEEP_S,
    ScoringWorker,
)
from propulse.ports.errors import CriteriaMissing
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import NOW, MemoryCriteria, MemoryScores, new_score

TEXT = "Solution Architect, data and GenAI, Paris region."
SEPTEMBER = datetime(2026, 9, 30, 23, 0, tzinfo=UTC)
OCTOBER = datetime(2026, 10, 1, 0, 5, tzinfo=UTC)
FIRST_OCTOBER = date(2026, 10, 1)
FIRST_NOVEMBER = date(2026, 11, 1)
TODAY = date(2026, 9, 28)
CLI = {"X-ProPulse-Client": "cli"}
GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Clocks:
    def __init__(self) -> None:
        self.seconds = 0.0
        self.wall = SEPTEMBER

    def monotonic(self) -> float:
        return self.seconds

    def now(self) -> datetime:
        return self.wall


class Scripted:
    """Answers each Offer with its fixed status; ``ok`` stores a Score."""

    def __init__(self, scores: MemoryScores, statuses: dict[UUID, str]) -> None:
        self.scores = scores
        self.statuses = statuses

    def __call__(self, offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        status = self.statuses[offer.id]
        if status == "ok":
            return StageResult(
                status="ok", artifact=self.scores.add(new_score(offer.id, text=offer))
            )
        if status == "no-criteria":
            raise CriteriaMissing()
        return StageResult(status=status, reason=status)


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


class Rig:
    """Offers 1-4 answering ``degraded``, ``failed``, ``no-criteria`` and ``ok``."""

    def __init__(self) -> None:
        self.offers = MemoryOffers()
        self.added = [_offer(self.offers, number) for number in (1, 2, 3, 4)]
        self.scores = MemoryScores(self.added)
        statuses = ("degraded", "failed", "no-criteria", "ok")
        self.scorer = Scripted(
            self.scores,
            {offer.id: status for offer, status in zip(self.added, statuses, strict=True)},
        )
        self.clocks = Clocks()
        self.worker = ScoringWorker(
            self.scorer, self.offers, self.scores, clock=self.clocks.monotonic, now=self.clocks.now
        )
        self.service = OfferScoring(
            self.offers,
            self.scores,
            MemoryCriteria(),
            self.scorer,
            threshold=50,
            clock=lambda: NOW,
            parked=self.worker.parked,
        )

    def park_all(self) -> None:
        """Run until the cap refusal, the three failures and the missing criteria are parked."""
        self.worker.enqueue_stale()
        self.worker.run_pending()
        for hour in range(1, MAX_FAILURES):
            self.clocks.seconds = hour * STALE_SWEEP_S
            self.worker.sweep()
            self.worker.run_pending()


def _paused(service: OfferScoring) -> dict[int, Paused | None]:
    listed, _ = service.queue(include_all=True)
    return {dto.display_no: dto.paused for dto in listed}


def _pause(reason: PauseReason) -> Paused:
    return Paused(reason=reason, retry_on=FIRST_OCTOBER)


def test_the_worker_reports_each_parked_offer_with_its_reason_and_retry() -> None:
    rig = Rig()
    assert rig.worker.parked() == {}

    rig.park_all()

    refused, failing, missing, _ = rig.added
    assert rig.worker.parked() == {
        refused.id: _pause("cost_cap"),
        failing.id: _pause("max_failures"),
        missing.id: _pause("precondition"),
    }


def test_the_snapshot_is_immutable_and_unchanged_by_later_parks() -> None:
    rig = Rig()
    before = rig.worker.parked()
    rig.worker.enqueue_stale()
    rig.worker.run_pending()  # the cap refusal and the missing criteria are parked
    during = rig.worker.parked()
    for hour in range(1, MAX_FAILURES):
        rig.clocks.seconds = hour * STALE_SWEEP_S
        rig.worker.sweep()
        rig.worker.run_pending()  # the third failure parks one more

    assert before == {}
    assert {paused.reason for paused in during.values()} == {"cost_cap", "precondition"}
    assert len(rig.worker.parked()) == 3
    with pytest.raises(TypeError):
        during[rig.added[1].id] = _pause("max_failures")  # type: ignore[index]


def test_a_park_from_an_earlier_month_reads_as_queued_before_the_sweep() -> None:
    rig = Rig()
    rig.park_all()

    rig.clocks.wall = OCTOBER  # past midnight; the loop has not swept yet

    assert rig.worker.parked() == {}
    assert set(_paused(rig.service).values()) == {None}


def test_a_park_after_the_rollover_but_before_the_sweep_takes_the_new_month(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.clocks.wall = OCTOBER  # the worker still holds September: no sweep ran
    refused = rig.added[0]

    rig.worker.enqueue(refused)
    rig.worker.run_pending()

    assert rig.worker.parked() == {refused.id: Paused(reason="cost_cap", retry_on=FIRST_NOVEMBER)}
    [parked] = sink.by_event(PARKED_EVENT)
    assert parked.payload == {"reason": "cost_cap", "month": "2026-10"}


def test_the_list_and_the_detail_say_why_and_when() -> None:
    rig = Rig()
    rig.park_all()

    assert _paused(rig.service) == {
        1: _pause("cost_cap"),
        2: _pause("max_failures"),
        3: _pause("precondition"),
        4: None,  # scored
    }
    queued, _ = rig.service.queue()
    assert {dto.display_no for dto in queued if dto.paused is not None} == {1, 2, 3}
    assert rig.service.describe(rig.added[0]).paused == _pause("cost_cap")
    assert rig.service.describe(rig.added[3]).paused is None


def test_an_offer_waiting_its_turn_is_not_paused() -> None:
    rig = Rig()
    rig.worker.enqueue_stale()  # queued, not yet scored

    assert set(_paused(rig.service).values()) == {None}


def test_a_scored_offer_is_never_shown_as_paused() -> None:
    rig = Rig()
    [scored] = [offer for offer in rig.added if offer.display_no == 4]
    rig.scores.add(new_score(scored.id, text=scored))

    def everything_parked() -> Mapping[UUID, Paused]:
        return MappingProxyType({offer.id: _pause("precondition") for offer in rig.added})

    service = OfferScoring(
        rig.offers,
        rig.scores,
        MemoryCriteria(),
        rig.scorer,
        threshold=0,
        clock=lambda: NOW,
        parked=everything_parked,
    )

    assert service.describe(scored).paused is None
    assert _paused(service)[4] is None


def test_a_month_rollover_releases_the_pause_on_the_next_read() -> None:
    rig = Rig()
    rig.park_all()

    rig.clocks.wall = OCTOBER
    rig.worker.sweep()

    assert rig.worker.parked() == {}
    assert set(_paused(rig.service).values()) == {None}


def test_a_criteria_or_cv_change_releases_the_pause_on_the_next_read() -> None:
    rig = Rig()
    rig.park_all()

    rig.worker.enqueue_stale()  # what a criteria set or a CV confirm does

    assert set(_paused(rig.service).values()) == {None}


def test_without_a_worker_nothing_is_paused() -> None:
    rig = Rig()
    rig.park_all()
    service = OfferScoring(
        rig.offers, rig.scores, MemoryCriteria(), rig.scorer, threshold=50, clock=lambda: NOW
    )

    assert set(_paused(service).values()) == {None}


def test_the_api_sends_paused_only_when_parked() -> None:
    rig = Rig()
    rig.park_all()
    app = create_app(
        lambda: GREEN,
        offers=ManualOfferService(rig.offers),
        scoring=rig.service,
        criteria=rig.service,
        ttl=0,
    )
    client = TestClient(app, headers=CLI)

    listed: list[dict[str, Any]] = client.get("/api/offers?all=true").json()["data"]
    by_no = {item["display_no"]: item for item in listed}
    detail = client.get("/api/offers/3").json()["data"]

    assert by_no[1]["paused"] == {"reason": "cost_cap", "retry_on": "2026-10-01"}
    assert by_no[2]["paused"] == {"reason": "max_failures", "retry_on": "2026-10-01"}
    assert by_no[3]["paused"] == {"reason": "precondition", "retry_on": "2026-10-01"}
    assert "paused" not in by_no[4]
    assert detail["paused"] == {"reason": "precondition", "retry_on": "2026-10-01"}


def _dto(paused: Paused | None) -> OfferDTO:
    return describe(_offer(MemoryOffers(), 1), now=NOW, paused=paused)


def test_the_cli_line_and_the_show_lines_name_the_pause() -> None:
    capped = _dto(_pause("cost_cap"))
    failed = _dto(_pause("max_failures"))
    missing = _dto(_pause("precondition"))

    lines = observability.render_offers([capped, failed, missing, _dto(None)], today=TODAY)
    assert lines[0].endswith(
        "| paused: cost cap reached, retried on 1 October, or raise the cap and restart"
    )
    assert lines[1].endswith(f"| paused: scoring failed {MAX_FAILURES} times, retried on 1 October")
    assert lines[2].endswith(
        "| paused: waiting for criteria or CV, retried when they change or on 1 October"
    )
    assert "paused" not in lines[3]
    assert observability.render_offer(failed, today=TODAY)[-1] == (
        f"paused: scoring failed {MAX_FAILURES} times, retried on 1 October"
    )
    assert observability.render_offer(missing, today=TODAY)[-1] == (
        "paused: waiting for criteria or CV, retried when they change or on 1 October"
    )


def test_a_retry_in_another_year_names_the_year() -> None:
    january = Paused.of("max_failures", "2026-12")

    assert describe_pause(january, today=date(2026, 12, 15)) == (
        f"scoring failed {MAX_FAILURES} times, retried on 1 January 2027"
    )
    assert describe_pause(january, today=date(2027, 1, 1)).endswith("retried on 1 January")
    assert "retried on 1 January" in describe_pause(january)  # the system clock by default


def test_every_pause_reason_has_its_wording() -> None:
    assert set(PAUSE_REASONS) == set(get_args(PauseReason.__value__))


def test_describe_drops_the_pause_of_a_scored_offer() -> None:
    offer = _offer(MemoryOffers(), 1)
    stored = MemoryScores([offer]).add(new_score(offer.id, text=offer))

    dto = describe(offer, now=NOW, score=stored, paused=_pause("precondition"))

    assert dto.paused is None
    assert "paused" not in dto.to_json()


def test_the_retry_date_is_the_first_of_the_next_utc_month() -> None:
    assert Paused.of("cost_cap", "2026-09").retry_on == FIRST_OCTOBER
    assert Paused.of("max_failures", "2026-12").retry_on == date(2027, 1, 1)
    assert Paused.of("precondition", "2026-09").retry_on == FIRST_OCTOBER
    assert next_month_start("2026-01") == date(2026, 2, 1)
    with pytest.raises(ValueError, match="YYYY-MM"):
        next_month_start("2026-13")


@pytest.mark.parametrize(
    "raw",
    [
        {"reason": "precondition"},
        {"reason": "cost_cap", "retry_on": None},
        {"reason": "cost_cap", "retry_on": "2026-10-02"},
        {"reason": "tired", "retry_on": "2026-10-01"},
    ],
)
def test_a_pause_without_a_first_of_month_retry_is_refused(raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Paused.model_validate(raw)


def test_a_failure_short_of_the_park_reads_as_failed_until_parked() -> None:
    """Story 9.1: the readiness says ``scoring_failed``, not ``scoring``, after a failure."""
    rig = Rig()
    cap, failing, _, scored = rig.added

    rig.worker.enqueue_stale()
    rig.worker.run_pending()

    assert rig.worker.failed(failing.id)
    assert not rig.worker.failed(scored.id)
    assert not rig.worker.failed(cap.id)  # parked at once: its reason is shown instead
    rig.park_all()
    assert not rig.worker.failed(failing.id)  # parked after MAX_FAILURES
