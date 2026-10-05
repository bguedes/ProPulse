"""Story 9.2: a job's scope. An ``answers`` job runs the answers-only stage alone, on the one
generation worker, under the one-in-flight rule, and survives a restart like a ``full`` one."""

import threading
import time
from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.jobs import (
    RESUMED_ANNOTATION,
    WAITING_ANNOTATION,
    JobStatus,
    NewJobEvent,
    stages_of,
)
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.generation import (
    PROGRESS_FAILED_EVENT,
    STARTED_EVENT,
    GenerationService,
    GenerationWorker,
    JobRunner,
    adapt_stage,
    answers_stage,
)
from propulse.ports.errors import NotAdapted, OfferInputInvalid, OfferNotFound, StoreError
from tests.fixtures.adapt_rig import Rig
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.answer_lists import SettableLists, questions
from tests.fixtures.answers import build_answers_stage, fields_of
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.jobs import MemoryJobs

WHY = "Why this team?"
NEW_QUESTION = "What would you change first?"
BUDGET = 300
WAIT_S = 10.0


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Scoped:
    """The adaptation rig behind a runner wired with both scopes, its field list settable."""

    def __init__(self, jobs: MemoryJobs | None = None, *, wired: bool = True) -> None:
        self.rig = Rig(adapted_document())
        self.lists = SettableLists(questions((WHY, BUDGET, "q1")))
        self.rig.answers = build_answers_stage(
            self.rig.gateway,
            self.rig.adaptations,
            self.rig.stage.cache_key,
            self.rig.drafts,
            inputs=self.rig.inputs,
            field_lists=self.lists,
        )
        self.jobs = MemoryJobs() if jobs is None else jobs
        stages = {
            "adapt": adapt_stage(self.rig.stage.run),
            "answers": answers_stage(self.rig.answers.run),
        }
        only = answers_stage(self.rig.answers.run_answers) if wired else None
        self.runner = JobRunner(self.jobs, self.find, stages, answers_only=only)  # type: ignore[arg-type]
        self.worker = GenerationWorker(self.runner, self.jobs, queue_poll_s=0.01, gate_poll_s=0.01)
        self.service = GenerationService(
            self.find,
            self.rig.stage.cache_key,
            self.jobs,
            self.worker,
            answers_ready=self.rig.answers.cache_key,
        )

    @property
    def offer(self) -> Offer:
        return self.rig.offer

    def find(self, ref: UUID | int) -> Offer:
        if ref in (self.offer.id, self.offer.display_no):
            return self.offer
        raise OfferNotFound(str(ref))

    def generated(self) -> None:
        """A full job run to its end, then the model calls forgotten."""
        self.service.start(self.offer.id)
        self.worker.run_pending()
        self.rig.gateway.calls.clear()

    def drafted(self) -> list[list[str]]:
        return [
            fields_of(messages)
            for role, messages, *_ in self.rig.gateway.calls
            if role is LlmRole.ANSWER_DRAFTER
        ]


def test_an_answers_job_runs_the_answers_stage_only(sink: RecordingSink) -> None:
    gen = Scoped()
    gen.generated()
    adaptations = len(gen.rig.adaptations.rows)
    gen.lists.set(questions((WHY, BUDGET, "q1"), (NEW_QUESTION, BUDGET, "q2")))

    started = gen.service.start(gen.offer.display_no, scope="answers")
    assert gen.worker.run_pending() == 1

    assert started.created and started.scope == "answers"
    job = gen.jobs.jobs[started.job_id]
    assert (job.scope, job.status, job.result) == ("answers", JobStatus.FINISHED, "ok")
    assert {event.stage for event in gen.jobs.events[job.id]} == {"answers"}
    n = gen.offer.display_no
    assert gen.jobs.annotations(job.id) == [
        f"Drafting answers for Offer #{n}",
        "Attempt 1 of 3",
        f"Answers drafted for Offer #{n}",
    ]
    assert LlmRole.CV_ADAPTER not in [call[0] for call in gen.rig.gateway.calls]
    assert gen.drafted() == [[NEW_QUESTION]]
    assert len(gen.rig.adaptations.rows) == adaptations  # the CV is untouched
    assert (job.summary.answers, job.summary.answers_result) == (2, "ok")
    assert (job.summary.answers_drafted, job.summary.answers_kept) == (1, 1)
    assert job.summary.answer_flags_new == 0
    [entry] = [e for e in sink.by_event(STARTED_EVENT) if e.payload["scope"] == "answers"]
    assert entry.payload == {"job_id": str(job.id), "force": False, "scope": "answers"}


def test_an_answers_job_with_nothing_new_is_a_stored_result(sink: RecordingSink) -> None:
    gen = Scoped()
    gen.generated()

    started = gen.service.start(gen.offer.id, scope="answers")
    gen.worker.run_pending()

    assert gen.rig.gateway.calls == []
    assert gen.jobs.annotations(started.job_id)[-1].endswith("(stored result)")


@pytest.mark.parametrize(("first", "second"), [("full", "answers"), ("answers", "full")])
def test_a_start_of_either_scope_answers_the_job_in_flight(
    sink: RecordingSink, first: str, second: str
) -> None:
    gen = Scoped()
    gen.generated()

    one = gen.service.start(gen.offer.id, scope=first)  # type: ignore[arg-type]
    two = gen.service.start(gen.offer.id, scope=second)  # type: ignore[arg-type]

    assert two.job_id == one.job_id and not two.created
    assert two.scope == first  # the reply names the scope of the job in flight
    assert len([job for job in gen.jobs.jobs.values() if job.in_flight]) == 1
    assert len(sink.by_event(STARTED_EVENT)) == 2  # the first full job, then this one


def test_an_answers_job_is_refused_without_an_adaptation(sink: RecordingSink) -> None:
    gen = Scoped()

    with pytest.raises(NotAdapted):
        gen.service.start(gen.offer.id, scope="answers")

    assert gen.jobs.jobs == {}


def test_a_restart_resumes_an_answers_job_on_its_own_stage(sink: RecordingSink) -> None:
    gen = Scoped()
    gen.generated()
    gen.lists.set(questions((WHY, BUDGET, "q1"), (NEW_QUESTION, BUDGET, "q2")))
    jobs = gen.jobs
    job, _ = jobs.start(gen.offer.id, gen.offer.display_no, force=False, scope="answers")
    jobs.append(
        job.id,
        NewJobEvent(stage="answers", status="running", annotation="Drafting answers for Offer #1"),
        status=JobStatus.RUNNING,
    )
    restarted = Scoped.__new__(Scoped)
    restarted.__dict__.update(gen.__dict__)
    restarted.worker = GenerationWorker(gen.runner, jobs)  # a new process: nothing queued

    assert restarted.worker.resume() == 1
    assert restarted.worker.run_pending() == 1

    finished = jobs.jobs[job.id]
    assert (finished.scope, finished.result, finished.resumed) == ("answers", "ok", True)
    assert {event.stage for event in jobs.events[job.id]} == {"answers"}
    assert jobs.annotations(job.id)[1] == RESUMED_ANNOTATION
    assert gen.drafted() == [[NEW_QUESTION]]
    # Once more after another restart: the stored drafts come back without a call.
    gen.rig.gateway.calls.clear()
    again, _ = jobs.start(gen.offer.id, gen.offer.display_no, force=False, scope="answers")
    restarted.worker.resume()
    restarted.worker.run_pending()
    assert gen.rig.gateway.calls == []
    assert jobs.jobs[again.id].result == "ok"


def test_a_held_answers_job_waits_on_its_own_stage(sink: RecordingSink) -> None:
    gen = Scoped()
    gen.generated()
    green = threading.Event()

    gen.worker.start(green.is_set)
    try:
        started = gen.service.start(gen.offer.id, scope="answers")
        time.sleep(0.05)
        green.set()
        deadline = time.monotonic() + WAIT_S
        while gen.jobs.jobs[started.job_id].in_flight and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        gen.worker.stop()

    events = gen.jobs.events[started.job_id]
    assert (events[0].stage, events[0].annotation) == ("answers", WAITING_ANNOTATION)
    assert gen.jobs.jobs[started.job_id].result == "ok"


def test_an_answers_job_fails_when_its_stage_is_not_wired(sink: RecordingSink) -> None:
    gen = Scoped(wired=False)
    gen.generated()

    started = gen.service.start(gen.offer.id, scope="answers")
    gen.worker.run_pending()

    job = gen.jobs.jobs[started.job_id]
    assert (job.result, job.reason) == ("failed", "RuntimeError")


def test_each_scope_names_its_stages() -> None:
    assert stages_of("full") == ("adapt", "answers")
    assert stages_of("answers") == ("answers",)


def test_a_forced_answers_job_is_refused_before_anything(sink: RecordingSink) -> None:
    gen = Scoped()
    gen.generated()
    jobs = dict(gen.jobs.jobs)

    with pytest.raises(OfferInputInvalid):
        gen.service.start(gen.offer.id, force=True, scope="answers")

    assert gen.jobs.jobs == jobs


def test_an_answers_job_created_after_the_adaptation_went_is_cancelled(
    sink: RecordingSink,
) -> None:
    gen = Scoped()
    gen.generated()
    checks: list[bool] = []
    real = gen.rig.answers.cache_key

    def flaky(offer: Offer) -> str:
        checks.append(True)
        if len(checks) > 1:  # the second check, once the job exists, finds nothing
            raise NotAdapted(offer.display_no)
        return real(offer)

    gen.service = GenerationService(
        gen.find, gen.rig.stage.cache_key, gen.jobs, gen.worker, answers_ready=flaky
    )

    with pytest.raises(NotAdapted):
        gen.service.start(gen.offer.id, scope="answers")

    [cancelled] = [job for job in gen.jobs.jobs.values() if job.scope == "answers"]
    assert (cancelled.status, cancelled.result) == (JobStatus.FINISHED, "failed")
    assert gen.worker.run_pending() in (0, 1)
    assert not any(job.in_flight for job in gen.jobs.jobs.values())


def test_a_waiting_line_survives_an_unreadable_job(sink: RecordingSink) -> None:
    gen = Scoped()
    gen.generated()
    started = gen.service.start(gen.offer.id, scope="answers")

    def broken(job_id: UUID) -> None:
        raise StoreError("the store failed to read the generation jobs")

    real = gen.jobs.get
    gen.jobs.get = broken  # type: ignore[method-assign]
    try:
        gen.worker._waiting_for_models(started.job_id)  # noqa: SLF001 - the hold, alone
    finally:
        gen.jobs.get = real  # type: ignore[method-assign]

    last = gen.jobs.events[started.job_id][-1]
    assert (last.stage, last.annotation) == ("adapt", WAITING_ANNOTATION)
    assert sink.by_event(PROGRESS_FAILED_EVENT)
