"""Generation is a job (story 3.7): the start, the runner, the worker and the resume at boot."""

import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.cv import CvDocument
from propulse.domain.jobs import (
    MAX_ANNOTATION_LENGTH,
    RESUMED_ANNOTATION,
    WAITING_ANNOTATION,
    Job,
    JobStatus,
    JobSummary,
    NewJobEvent,
)
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.generation import (
    FINISHED_EVENT,
    INTERRUPTED_EVENT,
    PROGRESS_FAILED_EVENT,
    RESUMED_EVENT,
    STARTED_EVENT,
    WORKER_FAILED_EVENT,
    GenerationService,
    GenerationWorker,
    JobRunner,
    Progress,
    StageOutcome,
    adapt_stage,
    terminal_line,
)
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt import MAX_ATTEMPTS, attempt_line, gate_failed_lines
from propulse.ports.errors import (
    CostCapExceeded,
    JobNotFound,
    NoCvImported,
    OfferNotFound,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)
from tests.fixtures.adapt_rig import OFFER_TEXT, Rig
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document, score_in
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.jobs import MemoryJobs
from tests.fixtures.scoring import offer

SECRET = "PROPULSE-SECRET-IN-AN-EXCEPTION"
WAIT_S = 10.0


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Generation:
    """The adaptation rig's stage behind the job runner, worker and service, in memory."""

    def __init__(self, rig: Rig, jobs: MemoryJobs | None = None) -> None:
        self.rig = rig
        self.jobs = MemoryJobs() if jobs is None else jobs
        self.offers = {rig.offer.id: rig.offer}
        self.runner = JobRunner(self.jobs, self.find, {"adapt": adapt_stage(rig.stage.run)})
        self.worker = GenerationWorker(self.runner, self.jobs, queue_poll_s=0.01, gate_poll_s=0.01)
        self.service = GenerationService(self.find, rig.stage.cache_key, self.jobs, self.worker)

    def find(self, ref: UUID | int) -> Offer:
        for candidate in self.offers.values():
            if ref in (candidate.id, candidate.display_no):
                return candidate
        raise OfferNotFound(str(ref))

    def only_job(self) -> Job:
        [job] = self.jobs.jobs.values()
        return job


def _tone_dirty() -> CvDocument:
    doc = adapted_document()
    return doc.model_copy(
        update={"summary": (f"{ADAPTED_MARKER} Passionate architect of retrieval platforms.",)}
    )


def _no_text(texts: list[str], sink: RecordingSink) -> None:
    for text in (ADAPTED_MARKER, OFFER_TEXT, "Passionate", "Designed a retrieval platform"):
        assert all(text not in line for line in texts)
        assert text not in sink.dumps()


def test_start_answers_a_queued_job_at_once_then_the_worker_runs_it(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))

    started = gen.service.start(gen.rig.offer.display_no)

    assert started.created and started.display_no == gen.rig.offer.display_no
    assert gen.rig.gateway.calls == []  # nothing ran yet
    assert gen.only_job().status is JobStatus.QUEUED
    assert gen.worker.run_pending() == 1
    job = gen.only_job()
    n = gen.rig.offer.display_no
    assert gen.jobs.annotations(job.id) == [
        f"Adapting CV for Offer #{n}",
        "Attempt 1 of 3",
        f"CV adapted for Offer #{n}",
    ]
    assert [event.status for event in gen.jobs.events[job.id]] == ["running", "running", "ok"]
    assert [event.seq for event in gen.jobs.events[job.id]] == [1, 2, 3]
    assert (job.status, job.result, job.reason) == (JobStatus.FINISHED, "ok", None)
    assert job.summary == JobSummary()
    [entry] = sink.by_event(STARTED_EVENT)
    assert entry.payload == {"job_id": str(job.id), "force": False}
    [finished] = sink.by_event(FINISHED_EVENT)
    assert (finished.status, finished.payload["stage"]) == ("ok", "adapt")


def test_a_second_request_answers_the_job_in_flight(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))

    first = gen.service.start(gen.rig.offer.id, force=True)
    second = gen.service.start(gen.rig.offer.display_no)

    assert (first.created, second.created) == (True, False)
    assert second.job_id == first.job_id
    assert gen.worker.run_pending() == 1  # queued once
    assert gen.only_job().force
    assert len(sink.by_event(STARTED_EVENT)) == 1


def test_a_finished_job_lets_the_next_request_start_another(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    first = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    second = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    assert second.created and second.job_id != first.job_id
    assert gen.jobs.annotations(second.job_id)[-1].endswith("(stored result)")
    assert gen.jobs.jobs[second.job_id].summary.cache_hit


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        (lambda rig: rig.offer.model_copy(update={"hydration": "snippet_only"}), OfferNotHydrated),
        (lambda rig: offer(description=OFFER_TEXT), OfferNotScored),
        (lambda rig: (setattr(rig.inputs, "versions", []), rig.offer)[1], NoCvImported),
    ],
)
def test_a_missing_precondition_refuses_before_any_job(
    sink: RecordingSink, setup: object, error: type[Exception]
) -> None:
    rig = Rig(adapted_document())
    target = setup(rig)  # type: ignore[operator]
    gen = Generation(rig)
    gen.offers = {target.id: target}

    with pytest.raises(error):
        gen.service.start(target.id)

    assert gen.jobs.jobs == {}
    assert gen.worker.run_pending() == 0
    assert rig.gateway.calls == []


def test_an_unknown_offer_is_not_found(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))

    with pytest.raises(OfferNotFound):
        gen.service.start(999)

    assert gen.jobs.jobs == {}


def test_each_failed_gate_is_a_progress_line_with_codes_only(sink: RecordingSink) -> None:
    gen = Generation(Rig(_tone_dirty(), adapted_document()))

    started = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    lines = gen.jobs.annotations(started.job_id)
    assert lines[1:4] == ["Attempt 1 of 3", "Attempt 1 of 3: tone check failed", "Attempt 2 of 3"]
    assert gen.only_job().result == "ok"
    _no_text(lines, sink)


def test_a_stage_that_raises_fails_with_its_type_name_only(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    gen = Generation(rig)

    def broken(offer: Offer, force: bool, progress: Progress) -> StageOutcome:
        raise RuntimeError(SECRET)

    gen.runner = JobRunner(gen.jobs, gen.find, {"adapt": broken})
    gen.worker = GenerationWorker(gen.runner, gen.jobs)
    gen.service = GenerationService(gen.find, rig.stage.cache_key, gen.jobs, gen.worker)

    started = gen.service.start(rig.offer.id)
    gen.worker.run_pending()

    job = gen.only_job()
    assert (job.status, job.result, job.reason) == (JobStatus.FINISHED, "failed", "RuntimeError")
    last = gen.jobs.events[started.job_id][-1]
    assert (last.status, last.annotation) == ("failed", "CV adaptation failed: RuntimeError")
    assert SECRET not in sink.dumps()


def test_a_vanished_offer_fails_the_stage(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)
    gen.offers = {}

    gen.worker.run_pending()

    assert gen.jobs.jobs[started.job_id].reason == "OfferNotFound"


def test_a_cap_refusal_ends_the_job_degraded_with_its_reason(sink: RecordingSink) -> None:
    gen = Generation(Rig(CostCapExceeded(month_to_date=10, projection=5, cap=12)))

    started = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    job = gen.only_job()
    assert (job.status, job.result) == (JobStatus.FINISHED, "degraded")
    assert job.reason is not None and "cost cap" in job.reason
    last = gen.jobs.events[started.job_id][-1]
    assert last.status == "degraded"
    assert last.annotation == f"CV adaptation degraded: {job.reason}"


def test_a_restart_resumes_a_running_job_from_its_run_key(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    rig.stage.run(rig.offer)  # the adaptation was stored before the restart
    calls = len(rig.gateway.calls)
    jobs = MemoryJobs()
    job, _ = jobs.start(rig.offer.id, rig.offer.display_no, force=False)
    jobs.append(
        job.id,
        NewJobEvent(stage="adapt", status="running", annotation="Adapting CV for Offer #1"),
        status=JobStatus.RUNNING,
    )
    gen = Generation(rig, jobs)  # a new process: nothing queued in memory

    assert gen.worker.resume() == 1
    resumed = jobs.jobs[job.id]
    assert (resumed.status, resumed.resumed, resumed.force) == (JobStatus.QUEUED, True, False)
    assert gen.worker.run_pending() == 1

    finished = jobs.jobs[job.id]
    assert (finished.result, finished.summary.cache_hit) == ("ok", True)
    assert len(rig.gateway.calls) == calls  # no model call: the stored adaptation came back
    lines = jobs.annotations(job.id)
    assert lines[1] == RESUMED_ANNOTATION
    assert lines[-1].endswith("(stored result)")
    assert [entry.payload["job_id"] for entry in sink.by_event(RESUMED_EVENT)] == [str(job.id)]


def test_a_resumed_job_keeps_its_force(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    rig.stage.run(rig.offer)
    calls = len(rig.gateway.calls)
    jobs = MemoryJobs()
    job, _ = jobs.start(rig.offer.id, rig.offer.display_no, force=True)
    gen = Generation(rig, jobs)

    gen.worker.resume()
    gen.worker.run_pending()

    finished = jobs.jobs[job.id]
    assert (finished.force, finished.result, finished.summary.cache_hit) == (True, "ok", False)
    assert len(rig.gateway.calls) > calls  # forced: the models were called again


def test_resume_skips_a_job_it_cannot_requeue_and_reports_it(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    jobs = MemoryJobs()
    job, _ = jobs.start(rig.offer.id, 1, force=False)
    jobs.fail_appends = True

    assert Generation(rig, jobs).worker.resume() == 0

    [entry] = sink.by_event(WORKER_FAILED_EVENT)
    assert entry.payload == {"job_id": str(job.id), "error_type": "StoreError"}


def test_resume_reports_an_unreadable_store(sink: RecordingSink) -> None:
    jobs = MemoryJobs()

    def broken() -> tuple[Job, ...]:
        raise StoreError("the store failed to read the generation jobs")

    jobs.unfinished = broken  # type: ignore[method-assign]

    assert Generation(Rig(), jobs).worker.resume() == 0
    [entry] = sink.by_event(WORKER_FAILED_EVENT)
    assert entry.payload == {"error_type": "StoreError"}


def test_a_lost_progress_line_is_reported_and_the_stage_goes_on(sink: RecordingSink) -> None:
    class FlakyJobs(MemoryJobs):
        def append(
            self, job_id: UUID, event: NewJobEvent, *, status: JobStatus | None = None
        ) -> object:
            if event.annotation.startswith("Attempt"):
                raise StoreError("the store failed to write the generation job")
            return super().append(job_id, event, status=status)

    gen = Generation(Rig(adapted_document()), FlakyJobs())

    started = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    assert gen.jobs.jobs[started.job_id].result == "ok"
    assert len(sink.by_event(PROGRESS_FAILED_EVENT)) == 1


def test_a_job_the_store_cannot_move_stays_in_flight_and_the_next_request_runs_it(
    sink: RecordingSink,
) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)
    gen.jobs.fail_appends = True

    assert gen.worker.run_pending() == 1

    entries = sink.by_event(WORKER_FAILED_EVENT)
    assert [entry.payload for entry in entries] == [
        {"job_id": str(started.job_id), "error_type": "StoreError"}
    ] * 2  # the start event, then the failed finish
    assert gen.jobs.jobs[started.job_id].in_flight  # stuck
    gen.jobs.fail_appends = False

    again = gen.service.start(gen.rig.offer.id)
    assert gen.worker.run_pending() == 1

    assert (again.created, again.job_id) == (False, started.job_id)
    assert gen.jobs.jobs[started.job_id].result == "ok"


class FinishFails(MemoryJobs):
    """A store whose first ``finish`` fails; ``failures`` of them when set higher."""

    def __init__(self, failures: int = 1) -> None:
        super().__init__()
        self.failures = failures

    def finish(self, job_id: UUID, event: NewJobEvent, **fields: object) -> object:
        if self.failures > 0:
            self.failures -= 1
            raise StoreError("the store failed to write the generation job")
        return super().finish(job_id, event, **fields)  # type: ignore[arg-type]


def test_a_failing_finish_finishes_the_job_failed_by_type_name(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()), FinishFails())

    started = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    job = gen.jobs.jobs[started.job_id]
    assert (job.status, job.result, job.reason) == (JobStatus.FINISHED, "failed", "StoreError")
    assert gen.jobs.annotations(started.job_id)[-1] == "CV adaptation failed: StoreError"
    assert len(sink.by_event(WORKER_FAILED_EVENT)) == 1


def test_a_finish_that_fails_twice_leaves_the_job_in_flight(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()), FinishFails(failures=2))

    started = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    assert gen.jobs.jobs[started.job_id].in_flight
    assert len(sink.by_event(WORKER_FAILED_EVENT)) == 2


def test_a_long_reason_is_clipped_to_the_annotation_limit(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    gen = Generation(rig)
    reason = "x" * (MAX_ANNOTATION_LENGTH * 2)

    def verbose(offer: Offer, force: bool, progress: Progress) -> StageOutcome:
        progress("y" * (MAX_ANNOTATION_LENGTH + 1))
        return StageOutcome(StageResult(status="failed", reason=reason), JobSummary())

    gen.runner = JobRunner(gen.jobs, gen.find, {"adapt": verbose})
    gen.worker = GenerationWorker(gen.runner, gen.jobs)
    gen.service = GenerationService(gen.find, rig.stage.cache_key, gen.jobs, gen.worker)

    started = gen.service.start(rig.offer.id)
    gen.worker.run_pending()

    job = gen.jobs.jobs[started.job_id]
    assert (job.result, job.reason) == ("failed", reason)
    lines = gen.jobs.annotations(started.job_id)
    assert all(len(line) <= MAX_ANNOTATION_LENGTH for line in lines)
    assert lines[-1].endswith("…") and lines[1].endswith("…")


def test_force_on_an_unforced_job_in_flight_is_named_ignored(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))

    first = gen.service.start(gen.rig.offer.id)
    forced = gen.service.start(gen.rig.offer.id, force=True)
    plain = gen.service.start(gen.rig.offer.id)

    assert (first.force_ignored, forced.force_ignored, plain.force_ignored) == (False, True, False)
    assert not gen.only_job().force


def test_a_stopping_worker_finishes_no_job(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)
    job = gen.jobs.jobs[started.job_id]
    calls = iter([False, True])  # stopped while the stage ran

    gen.runner.run(job, lambda: next(calls))

    assert gen.jobs.jobs[started.job_id].in_flight
    assert gen.jobs.annotations(started.job_id)[-1] == "Attempt 1 of 3"
    [entry] = sink.by_event(INTERRUPTED_EVENT)
    assert entry.payload == {"job_id": str(started.job_id), "stage": "adapt"}
    assert sink.by_event(FINISHED_EVENT) == []


def test_a_stopped_worker_starts_no_stage(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)

    gen.runner.run(gen.jobs.jobs[started.job_id], lambda: True)

    assert gen.jobs.annotations(started.job_id) == []
    assert gen.rig.gateway.calls == []


def test_stop_empties_the_queue_so_a_job_can_be_queued_again(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)

    gen.worker.stop()
    gen.worker.enqueue(started.job_id)

    assert gen.worker.run_pending() == 1


def test_start_refuses_while_the_previous_thread_runs(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    gen = Generation(rig)
    release = threading.Event()
    entered = threading.Event()

    def slow(offer: Offer, force: bool, progress: Progress) -> StageOutcome:
        entered.set()
        release.wait(WAIT_S)
        return StageOutcome(StageResult(status="ok"), JobSummary())

    gen.runner = JobRunner(gen.jobs, gen.find, {"adapt": slow})
    gen.worker = GenerationWorker(gen.runner, gen.jobs, queue_poll_s=0.01)
    gen.service = GenerationService(gen.find, rig.stage.cache_key, gen.jobs, gen.worker)
    gen.worker.start()
    started = gen.service.start(rig.offer.id)
    assert entered.wait(WAIT_S)

    gen.worker.stop(timeout_s=0.01)
    with pytest.raises(RuntimeError, match="still running"):
        gen.worker.start()
    release.set()
    gen.worker.stop()

    assert gen.jobs.jobs[started.job_id].in_flight  # cut short by the stop: resumes at boot
    gen.worker.start()
    try:
        assert _wait_finished(gen, started.job_id).result == "ok"
    finally:
        gen.worker.stop()


def test_a_job_no_longer_in_flight_is_skipped(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)
    gen.jobs.finish(
        started.job_id,
        NewJobEvent(stage="adapt", status="failed", annotation="x"),
        result="failed",
        reason="x",
        summary=JobSummary(),
    )

    gen.worker.run_pending()

    assert gen.rig.gateway.calls == []


def test_the_service_reads_a_job_and_its_events(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    started = gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    snapshot = gen.service.snapshot(started.job_id)

    assert snapshot.job == gen.service.job(started.job_id)
    assert snapshot.events == gen.service.events_after(started.job_id, 0)
    assert gen.service.events_after(started.job_id, 2) == snapshot.events[2:]


def test_an_unknown_job_is_not_found(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    unknown = UUID(int=1)

    with pytest.raises(JobNotFound):
        gen.service.snapshot(unknown)
    with pytest.raises(JobNotFound):
        gen.service.job(unknown)


def test_a_runner_needs_every_stage() -> None:
    with pytest.raises(ValueError, match="adapt"):
        JobRunner(MemoryJobs(), lambda ref: offer(), {})


def _wait_finished(gen: Generation, job_id: UUID) -> Job:
    deadline = time.monotonic() + WAIT_S
    while gen.jobs.jobs[job_id].in_flight and time.monotonic() < deadline:
        time.sleep(0.01)
    return gen.jobs.jobs[job_id]


def test_the_worker_thread_runs_jobs_one_at_a_time(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    gen = Generation(rig)
    running = threading.Event()
    overlap: list[bool] = []
    real = adapt_stage(rig.stage.run)

    def watched(offer: Offer, force: bool, progress: Progress) -> StageOutcome:
        overlap.append(running.is_set())
        running.set()
        try:
            return real(offer, force, progress)
        finally:
            running.clear()

    gen.runner = JobRunner(gen.jobs, gen.find, {"adapt": watched})
    gen.worker = GenerationWorker(gen.runner, gen.jobs, queue_poll_s=0.01)
    gen.service = GenerationService(gen.find, rig.stage.cache_key, gen.jobs, gen.worker)
    other = offer(2, description=OFFER_TEXT)
    gen.offers = {**gen.offers, other.id: other}
    rig.scores.add(score_in(other.id))

    gen.worker.start()
    try:
        first = gen.service.start(rig.offer.id)
        second = gen.service.start(other.id)
        assert _wait_finished(gen, first.job_id).result == "ok"
        assert _wait_finished(gen, second.job_id).result == "ok"
    finally:
        gen.worker.stop()

    assert overlap == [False, False]


def test_a_red_gate_holds_the_job_until_the_worker_stops(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))

    gen.worker.start(lambda: False)
    try:
        started = gen.service.start(gen.rig.offer.id)
        time.sleep(0.1)
        assert gen.jobs.jobs[started.job_id].status is JobStatus.QUEUED
    finally:
        gen.worker.stop()

    assert gen.rig.gateway.calls == []
    assert gen.jobs.annotations(started.job_id) == [WAITING_ANNOTATION]  # once per hold


def test_a_held_job_runs_once_the_gate_turns_green(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    green = threading.Event()

    gen.worker.start(green.is_set)
    try:
        started = gen.service.start(gen.rig.offer.id)
        time.sleep(0.05)
        green.set()
        assert _wait_finished(gen, started.job_id).result == "ok"
    finally:
        gen.worker.stop()

    assert gen.jobs.annotations(started.job_id)[:2] == [
        WAITING_ANNOTATION,
        f"Adapting CV for Offer #{gen.rig.offer.display_no}",
    ]


def test_a_lost_waiting_line_is_reported(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    gen.jobs.fail_appends = True

    gen.worker.start(lambda: False)
    try:
        gen.service.start(gen.rig.offer.id)
        time.sleep(0.05)
    finally:
        gen.worker.stop()

    assert len(sink.by_event(PROGRESS_FAILED_EVENT)) == 1


def test_a_failing_gate_check_counts_as_red(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))

    def broken() -> bool:
        raise RuntimeError("probe")

    gen.worker.start(broken)
    try:
        gen.service.start(gen.rig.offer.id)
        time.sleep(0.05)
    finally:
        gen.worker.stop()
    gen.worker.stop()  # a second stop does nothing

    assert gen.rig.gateway.calls == []


def test_start_resumes_the_unfinished_jobs_first(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    jobs = MemoryJobs()
    job, _ = jobs.start(rig.offer.id, rig.offer.display_no, force=False)
    gen = Generation(rig, jobs)

    gen.worker.start()
    try:
        assert _wait_finished(gen, job.id).result == "ok"
    finally:
        gen.worker.stop()

    assert jobs.annotations(job.id)[0] == RESUMED_ANNOTATION


# ------------------------------------------------------------------ the adapt stage's progress


def test_the_adapt_stage_reports_each_attempt_and_each_failed_gate(sink: RecordingSink) -> None:
    rig = Rig(*[_tone_dirty()] * MAX_ATTEMPTS)
    lines: list[str] = []

    result = rig.stage.run(rig.offer, on_progress=lines.append)

    assert result.status == "ok"  # kept flagged
    assert lines == [
        "Attempt 1 of 3",
        "Attempt 1 of 3: tone check failed",
        "Attempt 2 of 3",
        "Attempt 2 of 3: tone check failed",
        "Attempt 3 of 3",
        "Attempt 3 of 3: tone check failed",
    ]


def test_a_cache_hit_reports_no_attempt(sink: RecordingSink) -> None:
    rig = Rig(adapted_document())
    rig.stage.run(rig.offer)
    lines: list[str] = []

    assert rig.stage.run(rig.offer, on_progress=lines.append).cache_hit
    assert lines == []


@pytest.mark.parametrize(
    ("claims", "detected", "tone", "missing", "gates"),
    [
        (False, None, True, (), ["claim"]),
        (True, "fr", True, (), ["language"]),
        (True, None, False, (), ["tone"]),
        (True, None, True, ("RAG",), ["keyword"]),
        (False, "fr", False, ("RAG",), ["claim", "language", "tone", "keyword"]),
    ],
)
def test_every_gate_has_its_line(
    claims: bool, detected: str | None, tone: bool, missing: tuple[str, ...], gates: list[str]
) -> None:
    gated = SimpleNamespace(
        verdict=SimpleNamespace(passed=claims),
        detected=detected,
        tone=SimpleNamespace(passed=tone),
        missing=missing,
    )

    lines = gate_failed_lines(gated, 2)  # type: ignore[arg-type]

    assert lines == tuple(f"{attempt_line(2)}: {gate} check failed" for gate in gates)
    assert "RAG" not in " ".join(lines)


def test_the_stage_labels_follow_the_stage_result() -> None:
    ok = StageResult(status="ok", cache_hit=True)
    failed = StageResult(status="failed")

    assert terminal_line("adapt", 4, ok) == "CV adapted for Offer #4 (stored result)"  # type: ignore[arg-type]
    assert terminal_line("adapt", 4, failed) == "CV adaptation failed: check the app's output"  # type: ignore[arg-type]


def test_the_roles_are_the_stage_s_own(sink: RecordingSink) -> None:
    gen = Generation(Rig(adapted_document()))
    gen.service.start(gen.rig.offer.id)
    gen.worker.run_pending()

    assert gen.rig.gateway.roles() == [LlmRole.CV_ADAPTER, LlmRole.CLAIM_EXTRACTOR]
