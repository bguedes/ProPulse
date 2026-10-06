"""Story 9.4: overnight, the best offers are already written.

The selection, the run's one budget, the pauses (hosted roles read per run, the cost cap from
the jobs' structured mark and from the ledger), retries after an infrastructure failure, jobs
stored before text hashes, the user's job jumping the queue and joining an automatic one, the
resume after a restart, the audit entry, the settle thread (rerun, stop, restart), and an
automatic job that freezes, fills and marks nothing.
"""

import threading
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.ids import uuid7
from propulse.domain.jobs import JOINED_ANNOTATION, JobResult, JobStatus, JobSummary, NewJobEvent
from propulse.domain.offers import Offer
from propulse.domain.scorable import text_hash
from propulse.domain.scoring import OfferScore
from propulse.pipeline.auto_generation import AUTO_QUEUED_EVENT, AutoGeneration, AutoSettings
from propulse.pipeline.generation import (
    STARTED_EVENT,
    GenerationService,
    GenerationWorker,
    JobRunner,
    Progress,
    StageOutcome,
    StageRun,
)
from propulse.pipeline.results import StageResult
from propulse.ports.errors import NoCvImported, OfferNotFound, StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.jobs import MemoryJobs
from tests.fixtures.scoring import SEEN_AT, new_score, offer

NOW = datetime(2026, 10, 5, 4, 0, tzinfo=UTC)
CAP = 10_000_000
OFFER_TEXT = "We build RAG platforms."
"""The fixture Offers' text: never in an audit entry."""
SETTINGS = AutoSettings(enabled=True, threshold=70, max_per_run=10)
JOINED = "job.joined"


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _score(target: Offer, points: int, *, current: bool = True) -> OfferScore:
    row = new_score(target.id, points, text=target if current else None)
    if not current:  # judged another text: a guess on the snippet, before the hydration
        row = row.model_copy(update={"text_hash": "0" * 16})
    return OfferScore(**row.model_dump(), created_at=SEEN_AT)


def _ok_stage(ran: list[tuple[UUID, str]], stage: str) -> StageRun:
    def run(target: Offer, force: bool, progress: Progress) -> StageOutcome:
        del force, progress
        ran.append((target.id, stage))
        result = StageResult[BaseModel](status="ok")
        summary = JobSummary() if stage == "adapt" else JobSummary(answers=1)
        return StageOutcome(result, summary)

    return run


class Rig:
    """Offers, their Scores and Applications, the real service, worker and runner, in memory."""

    def __init__(self, settings: AutoSettings = SETTINGS) -> None:
        self.offers: dict[UUID, Offer] = {}
        self.scores: dict[UUID, OfferScore] = {}
        self.applications: dict[UUID, Application] = {}
        self.adapted: set[UUID] = set()
        self.first_scored: dict[UUID, str] = {}
        self.pending = [0, 0]
        self.no_cv = False
        self.role: str | None = None
        self.money: tuple[int, int] | None = None
        self.ran: list[tuple[UUID, str]] = []
        self.jobs = MemoryJobs()
        stages = {"adapt": _ok_stage(self.ran, "adapt"), "answers": _ok_stage(self.ran, "answers")}
        self.runner = JobRunner(self.jobs, self.find, stages, answers_only=stages["answers"])
        self.worker = GenerationWorker(self.runner, self.jobs, queue_poll_s=0.01)
        self.service = GenerationService(self.find, self.preconditions, self.jobs, self.worker)
        self.auto = self.build(settings)

    def build(self, settings: AutoSettings, **changes: object) -> AutoGeneration:
        options: dict[str, object] = {
            "hosted_role": lambda: self.role,
            "budget": lambda: self.money,
            "adapted": lambda target: target.id in self.adapted,
            "first_scored_at": lambda target: self.first_scored.get(target.id),
            "pending": (lambda: self.pending[0], lambda: self.pending[1]),
            "clock": lambda: NOW,
            "poll_s": 0.0,
            "max_wait_s": 60.0,
            **changes,
        }
        return AutoGeneration(
            lambda: list(self.offers.values()),
            self.current,
            self.applications.get,
            self.jobs,
            self.service,
            settings,
            **options,  # type: ignore[arg-type]
        )

    def add(self, points: int | None, display_no: int, **changes: object) -> Offer:
        target = offer(display_no).model_copy(update=changes)
        self.offers[target.id] = target
        if points is not None:
            self.scores[target.id] = _score(target, points)
        return target

    def current(self, offer_ids: Sequence[UUID]) -> Mapping[UUID, OfferScore]:
        return {i: self.scores[i] for i in offer_ids if i in self.scores}

    def find(self, ref: UUID | int) -> Offer:
        for candidate in self.offers.values():
            if ref in (candidate.id, candidate.display_no):
                return candidate
        raise OfferNotFound(str(ref))

    def preconditions(self, target: Offer) -> str:
        if self.no_cv:
            raise NoCvImported
        return "key"

    def automatic(self) -> list[UUID]:
        return [job.offer_id for job in self.jobs.jobs.values() if job.trigger == "auto"]

    def adapted_order(self) -> list[UUID]:
        return [offer_id for offer_id, stage in self.ran if stage == "adapt"]

    def finished(  # noqa: PLR0913 - one stored job, as a test needs it
        self,
        target: Offer,
        result: JobResult,
        *,
        auto: bool = True,
        summary: JobSummary | None = None,
        text: str | None = "current",
        finished_at: str = "2026-10-02T04:00:00.000Z",
    ) -> None:
        job, _ = self.jobs.start(
            target.id,
            target.display_no,
            force=False,
            actor="system" if auto else "bruno",
            trigger="auto" if auto else "manual",
            text_hash=text_hash(target) if text == "current" else text,
        )
        self.jobs.finish(
            job.id,
            NewJobEvent(stage="adapt", status=result, annotation="CV adaptation"),
            result=result,
            reason=None if result == "ok" else "LlmUnavailable",
            summary=summary or JobSummary(),
        )
        stored = self.jobs.jobs[job.id]
        self.jobs.jobs = {
            **self.jobs.jobs,
            job.id: stored.model_copy(update={"finished_at": finished_at}),
        }


def _application(target: Offer, status: ApplicationStatus) -> Application:
    return Application(id=uuid7(), offer_id=target.id, status=status, created_at=SEEN_AT)


# ------------------------------------------------------------------------------ selection
def test_a_hydrated_offer_with_a_current_score_at_the_threshold_is_queued(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    at = rig.add(70, 1)
    rig.add(69, 2)

    plan = rig.auto.consider()

    assert plan.queued == (at.id,)
    [job] = rig.jobs.jobs.values()
    assert (job.actor, job.trigger, job.force, job.scope) == ("system", "auto", False, "full")


def test_the_threshold_is_configurable() -> None:
    rig = Rig(AutoSettings(enabled=True, threshold=85, max_per_run=10))
    rig.add(84, 1)
    high = rig.add(85, 2)

    assert rig.auto.consider().queued == (high.id,)


def test_thin_hidden_or_unscored_offers_are_never_candidates() -> None:
    rig = Rig()
    rig.add(95, 1, hydration="snippet_only", description=None)
    rig.add(95, 2, is_hidden=True)
    rig.add(None, 3)
    stale = rig.add(None, 4)
    rig.scores[stale.id] = _score(stale, 95, current=False)  # judged its snippet (QF-2)

    plan = rig.auto.consider()

    assert plan.queued == ()
    assert sum(len(ids) for ids in plan.skipped.values()) == 0
    assert rig.jobs.jobs == {}


def test_an_offer_past_identified_is_never_a_candidate_a_dream_one_is() -> None:
    rig = Rig()
    sent = rig.add(95, 1)
    rig.applications[sent.id] = _application(sent, ApplicationStatus.SUBMITTED_MANUALLY)
    open_ = rig.add(90, 2)
    rig.applications[open_.id] = _application(open_, ApplicationStatus.IDENTIFIED)
    dream = rig.add(80, 3, is_dream=True)

    assert rig.auto.consider().queued == (open_.id, dream.id)


def test_an_offer_generated_for_its_text_or_already_adapted_is_skipped() -> None:
    rig = Rig()
    generated = rig.add(95, 1)
    rig.service.start(generated.id)
    rig.worker.run_pending()
    adapted = rig.add(90, 2)
    rig.adapted.add(adapted.id)

    plan = rig.auto.consider()

    assert plan.queued == ()
    assert set(plan.skipped["already_generated"]) == {generated.id, adapted.id}


def test_a_new_text_is_generated_again_once() -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.auto.consider()
    rig.worker.run_pending()
    assert rig.auto.consider().queued == ()

    pasted = target.model_copy(update={"description": "A longer posting, pasted again."})
    rig.offers[target.id] = pasted
    rig.scores[target.id] = _score(pasted, 95)

    assert rig.auto.consider().queued == (target.id,)


def test_a_missing_precondition_or_an_unreadable_store_is_counted_apart(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    missing, unreadable, fine = rig.add(95, 1), rig.add(94, 2), rig.add(93, 3)

    def adapted(target: Offer) -> bool:
        if target.id == missing.id:
            raise NoCvImported
        if target.id == unreadable.id:
            raise StoreUnavailable("the store failed to read the adaptations")
        return False

    rig.auto = rig.build(SETTINGS, adapted=adapted)

    assert rig.auto.consider().queued == (fine.id,)
    [entry] = sink.by_event(AUTO_QUEUED_EVENT)
    assert entry.payload["precondition_missing_ids"] == (str(missing.id),)
    assert entry.payload["adapted_unreadable_ids"] == (str(unreadable.id),)


# ------------------------------------------------------------------------------ retries
def test_an_infrastructure_failure_is_retried_at_most_twice_per_text() -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.finished(target, "failed")

    assert rig.auto.consider().queued == (target.id,)  # one failure: retried
    [retry] = [j for j in rig.jobs.jobs.values() if j.in_flight]
    rig.jobs.finish(
        retry.id,
        NewJobEvent(stage="adapt", status="failed", annotation="CV adaptation failed"),
        result="failed",
        reason="LlmUnavailable",
        summary=JobSummary(),
    )

    plan = rig.auto.consider()  # two failures: left with the failed tag

    assert plan.queued == () and plan.skipped["already_generated"] == (target.id,)


def test_a_gate_rejection_counts_as_generated() -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.finished(target, "failed", summary=JobSummary(adapt_rejected=True))

    assert rig.auto.consider().skipped["already_generated"] == (target.id,)


def test_a_job_stored_before_text_hashes_matches_when_made_after_the_text_was_scored() -> None:
    rig = Rig()
    before, after = rig.add(95, 1), rig.add(94, 2)
    rig.finished(before, "ok", auto=False, text=None)  # created 2026-09-29, the Offer's old text
    rig.first_scored[before.id] = "2026-09-30T00:00:00.000Z"
    rig.finished(after, "ok", auto=False, text=None)
    rig.first_scored[after.id] = "2026-09-01T00:00:00.000Z"

    plan = rig.auto.consider()

    assert plan.queued == (before.id,)
    assert plan.skipped["already_generated"] == (after.id,)


# ------------------------------------------------------------------------------ limits
def test_at_most_max_per_run_best_score_first(sink: RecordingSink) -> None:
    rig = Rig(AutoSettings(enabled=True, threshold=70, max_per_run=2))
    a, b, c = rig.add(75, 1), rig.add(99, 2), rig.add(88, 3)

    plan = rig.auto.consider()

    assert plan.queued == (b.id, c.id)
    assert plan.skipped["limit_reached"] == (a.id,)
    rig.worker.run_pending()
    assert rig.adapted_order() == [b.id, c.id]


def test_the_passes_of_one_settle_thread_share_one_budget() -> None:
    rig = Rig(AutoSettings(enabled=True, threshold=70, max_per_run=2))
    rig.add(99, 1)
    passes: list[int] = []
    original = rig.auto.consider

    def consider(offers: Sequence[Offer] | None = None, **kwargs: object) -> object:
        passes.append(int(kwargs["budget"]))  # type: ignore[call-overload]
        plan = original(offers, **kwargs)  # type: ignore[arg-type]
        if len(passes) == 1:  # a run landing meanwhile brings two more Offers: the rerun flag
            rig.add(98, 2)
            rig.add(97, 3)
            rig.auto.after_run_soon()
        return plan

    rig.auto.consider = consider  # type: ignore[method-assign]
    assert rig.auto.after_run_soon()
    thread = rig.auto._thread
    assert thread is not None
    thread.join(5.0)

    assert passes == [2, 1]  # the second pass may queue what the first left of the budget
    assert len(rig.automatic()) == 2


def test_disabled_queues_nothing(sink: RecordingSink) -> None:
    rig = Rig(AutoSettings(enabled=False, threshold=70, max_per_run=10))
    target = rig.add(95, 1)

    plan = rig.auto.consider()

    assert plan.queued == () and plan.skipped["disabled"] == (target.id,)
    assert rig.auto.pause() is None


def test_a_hosted_role_read_per_run_pauses_unless_opted_in(sink: RecordingSink) -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.role = "CV_ADAPTER"

    plan = rig.auto.consider()

    assert plan.queued == () and plan.skipped["hosted_role"] == (target.id,)
    pause = rig.auto.pause()
    assert pause is not None and (pause.reason, pause.role) == ("hosted_role", "CV_ADAPTER")
    rig.role = None  # routed back to a local model: the next run sees it
    assert rig.auto.consider().queued == (target.id,)
    assert rig.auto.pause() is None
    allowed = Rig(AutoSettings(enabled=True, threshold=70, max_per_run=10, hosted_allowed=True))
    allowed.role = "CV_ADAPTER"
    allowed_offer = allowed.add(95, 1)
    assert allowed.auto.consider().queued == (allowed_offer.id,)


# ------------------------------------------------------------------------------ the cost cap
def test_a_cap_refusal_pauses_for_the_month_and_its_offer_is_retried_once_lifted(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    refused = rig.add(95, 1)
    rig.finished(refused, "degraded", summary=JobSummary(cost_capped=True))
    other = rig.add(90, 2)

    plan = rig.auto.consider()

    assert plan.queued == ()
    assert set(plan.skipped["cost_cap_month"]) == {refused.id, other.id}  # never "generated"
    pause = rig.auto.pause()
    assert pause is not None and pause.reason == "cost_cap_month"
    assert rig.service.start(other.id).created  # the user's own click still generates it


def test_the_cap_pause_lifts_when_the_cap_is_raised_above_the_spend() -> None:
    rig = Rig()
    refused = rig.add(95, 1)
    rig.finished(refused, "degraded", summary=JobSummary(cost_capped=True))
    rig.money = (CAP - 100, CAP)
    assert rig.auto.consider().queued == ()

    rig.money = (CAP - 100, 2 * CAP)  # raised

    assert rig.auto.consider().queued == (refused.id,)


def test_a_refusal_of_last_month_no_longer_pauses() -> None:
    rig = Rig()
    refused = rig.add(95, 1)
    rig.finished(
        refused,
        "degraded",
        summary=JobSummary(cost_capped=True),
        finished_at="2026-09-30T23:00:00.000Z",
    )

    assert rig.auto.consider().queued == (refused.id,)


def test_a_cap_already_spent_by_the_user_s_jobs_pauses_hosted_runs_before_any_job() -> None:
    rig = Rig(AutoSettings(enabled=True, threshold=70, max_per_run=10, hosted_allowed=True))
    rig.role = "CV_ADAPTER"
    target = rig.add(95, 1)
    rig.money = (CAP - CAP // 20, CAP)  # within a tenth of the cap, no automatic refusal

    plan = rig.auto.consider()

    assert plan.queued == () and plan.skipped["cost_cap_month"] == (target.id,)
    rig.role = None  # local models cost nothing: the spend no longer matters
    assert rig.auto.consider().queued == (target.id,)


# ------------------------------------------------------------------------------ the queue
def test_the_user_s_job_runs_before_queued_automatic_jobs(sink: RecordingSink) -> None:
    rig = Rig()
    a, b = rig.add(95, 1), rig.add(90, 2)
    rig.auto.consider()
    mine = rig.add(40, 3)

    rig.service.start(mine.id)
    rig.worker.run_pending()

    assert rig.adapted_order() == [mine.id, a.id, b.id]


def test_joining_an_automatic_job_makes_it_the_user_s_and_moves_it_ahead(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    a, b = rig.add(95, 1), rig.add(90, 2)
    rig.auto.consider()

    joined = rig.service.start(b.id)
    rig.worker.run_pending()

    assert not joined.created and joined.joined and not joined.queued_after
    assert rig.adapted_order() == [b.id, a.id]
    job = rig.jobs.jobs[joined.job_id]
    assert job.joined_at is not None and job.owner == "bruno" and not job.automatic
    assert JOINED_ANNOTATION in rig.jobs.annotations(job.id)
    [entry] = sink.by_event(JOINED)
    assert entry.actor == "bruno" and entry.payload["queued_after"] is False
    assert len(rig.jobs.jobs) == 2


def test_a_different_request_on_a_joined_job_runs_right_after_it(sink: RecordingSink) -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.auto.consider()

    forced = rig.service.start(target.id, force=True)
    rig.worker.run_pending()

    assert forced.joined and forced.queued_after and not forced.force_ignored
    jobs = sorted(rig.jobs.jobs.values(), key=lambda job: job.created_at)
    assert [(job.trigger, job.force, job.status) for job in jobs] == [
        ("auto", False, JobStatus.FINISHED),
        ("manual", True, JobStatus.FINISHED),
    ]
    assert rig.adapted_order() == [target.id, target.id]


def test_an_automatic_job_resumed_after_a_restart_stays_behind_the_user_s(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    auto_offer = rig.add(95, 1)
    rig.auto.consider()
    mine = rig.add(40, 2)
    rig.service.start(mine.id)
    restarted = GenerationWorker(rig.runner, rig.jobs)

    assert restarted.resume() == 2
    restarted.run_pending()

    assert rig.adapted_order() == [mine.id, auto_offer.id]
    job = next(j for j in rig.jobs.jobs.values() if j.trigger == "auto")
    assert (job.status, job.resumed, job.actor) == (JobStatus.FINISHED, True, "system")


def test_a_job_in_flight_for_the_offer_is_not_queued_again(sink: RecordingSink) -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.service.start(target.id)

    plan = rig.auto.consider()

    assert plan.queued == () and plan.skipped["already_generated"] == (target.id,)
    assert len(rig.jobs.jobs) == 1


# ------------------------------------------------------------------------------ the audit
def test_job_started_names_the_system_and_job_auto_queued_carries_ids_only(
    sink: RecordingSink,
) -> None:
    rig = Rig(AutoSettings(enabled=True, threshold=70, max_per_run=1))
    best, other = rig.add(95, 1), rig.add(80, 2)

    rig.auto.consider()

    [started] = sink.by_event(STARTED_EVENT)
    assert started.actor == "system" and started.offer_id == best.id
    assert (started.payload["trigger"], started.payload["reason"]) == ("auto", "watcher_run")
    [entry] = sink.by_event(AUTO_QUEUED_EVENT)
    assert entry.actor == "system" and entry.status == "queued"
    assert (entry.payload["queued"], entry.payload["limit_reached"]) == (1, 1)
    assert entry.payload["queued_ids"] == (str(best.id),)
    assert entry.payload["limit_reached_ids"] == (str(other.id),)
    assert OFFER_TEXT not in sink.dumps()
    assert "Solution Architect" not in sink.dumps()


def test_a_start_that_fails_is_counted_with_its_error_type(sink: RecordingSink) -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.no_cv = True  # the start's own precondition check raises

    rig.auto.consider()

    [entry] = sink.by_event(AUTO_QUEUED_EVENT)
    assert entry.payload["start_failed_ids"] == (str(target.id),)
    assert entry.payload["start_errors"] == ("NoCvImported",)


def test_a_run_whose_reads_fail_still_writes_one_failed_entry(sink: RecordingSink) -> None:
    rig = Rig()
    rig.add(95, 1)

    def broken(offer_ids: object) -> Mapping[UUID, tuple[object, ...]]:
        raise StoreUnavailable("the store failed to read the generation jobs")

    rig.jobs.jobs_for_offers = broken  # type: ignore[assignment, method-assign]

    assert rig.auto.consider().queued == ()
    [entry] = sink.by_event(AUTO_QUEUED_EVENT)
    assert (entry.status, entry.payload["error_type"]) == ("failed", "StoreUnavailable")
    assert rig.jobs.jobs == {}


# ------------------------------------------------------------------------------ the thread
def test_after_a_run_it_waits_for_the_workers_to_settle(sink: RecordingSink) -> None:
    rig = Rig()
    target = rig.add(95, 1)
    looks: list[int] = []

    def scorer() -> int:
        looks.append(1)
        return 1 if len(looks) < 3 else 0

    rig.auto = rig.build(SETTINGS, pending=(scorer,))

    plan = rig.auto.after_run()

    assert plan is not None and plan.queued == (target.id,)
    assert len(looks) >= 4
    assert sink.by_event(AUTO_QUEUED_EVENT)[0].payload["settled"] is True


def test_a_run_that_never_settles_is_considered_after_the_longest_wait(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.add(95, 1)
    ticks = iter(range(0, 1000, 10))
    rig.auto = rig.build(
        SETTINGS, pending=(lambda: 1,), max_wait_s=30.0, monotonic=lambda: float(next(ticks))
    )

    plan = rig.auto.after_run()

    assert plan is not None and len(plan.queued) == 1
    assert sink.by_event(AUTO_QUEUED_EVENT)[0].payload["settled"] is False


def test_a_stop_ends_the_settle_thread_and_nothing_starts_after_it() -> None:
    rig = Rig()
    rig.add(95, 1)
    rig.pending[0] = 1  # never settles

    assert rig.auto.after_run_soon()
    rig.auto.stop(5.0)  # asked, then joined, bounded

    thread = rig.auto._thread
    assert thread is not None and not thread.is_alive()
    assert rig.jobs.jobs == {}
    assert not rig.auto.after_run_soon()  # stopped: no new thread


def test_a_stop_between_two_offers_starts_no_more(sink: RecordingSink) -> None:
    rig = Rig()
    first, _ = rig.add(95, 1), rig.add(90, 2)
    original = rig.service.start_auto

    def start_then_stop(target: Offer, *, reason: str) -> bool:
        created = original(target, reason=reason)
        rig.auto.request_stop()
        return created

    rig.service.start_auto = start_then_stop  # type: ignore[method-assign]

    plan = rig.auto.consider()

    assert plan.queued == (first.id,)
    assert sink.by_event(AUTO_QUEUED_EVENT)[0].status == "stopped"


def test_restart_lets_the_next_schedule_run_again() -> None:
    rig = Rig()
    rig.add(95, 1)
    rig.auto.request_stop()
    assert not rig.auto.after_run_soon()

    rig.auto.restart()

    assert rig.auto.after_run_soon()
    thread = rig.auto._thread
    assert thread is not None
    thread.join(5.0)
    assert len(rig.automatic()) == 1


def test_a_run_landing_while_one_settles_reruns_once_after_it() -> None:
    rig = Rig()
    gate = threading.Event()
    calls: list[int] = []

    def pending() -> int:
        calls.append(1)
        return 0 if gate.is_set() else 1

    rig.auto = rig.build(SETTINGS, pending=(pending,), max_wait_s=60.0)
    first = rig.add(95, 1)
    assert rig.auto.after_run_soon()
    second = rig.add(90, 2)
    assert not rig.auto.after_run_soon()  # the rerun flag, not a second thread
    gate.set()
    thread = rig.auto._thread
    assert thread is not None
    thread.join(5.0)

    assert not thread.is_alive()
    assert set(rig.automatic()) == {first.id, second.id}


def test_the_pause_is_cached_between_runs() -> None:
    rig = Rig()
    reads: list[int] = []
    original = rig.jobs.automatic_finished_since

    def counted(since: str) -> tuple[object, ...]:
        reads.append(1)
        return original(since)

    rig.jobs.automatic_finished_since = counted  # type: ignore[assignment, method-assign]

    for _ in range(5):
        rig.auto.pause()  # the list's polls
    assert len(reads) == 1
    rig.auto.consider()
    rig.auto.pause()
    assert len(reads) == 2


# ------------------------------------------------------------------------------ AD-28
def test_an_automatic_job_freezes_fills_and_marks_nothing(sink: RecordingSink) -> None:
    rig = Rig()
    target = rig.add(95, 1)
    rig.applications[target.id] = _application(target, ApplicationStatus.IDENTIFIED)

    rig.auto.consider()
    rig.worker.run_pending()

    [job] = rig.jobs.jobs.values()
    assert (job.status, job.result) == (JobStatus.FINISHED, "ok")
    assert rig.applications[target.id].status is ApplicationStatus.IDENTIFIED
    events = {entry.event for entry in sink.entries}
    assert events <= {STARTED_EVENT, AUTO_QUEUED_EVENT, "job.finished"}
