"""Story 9.4: the morning list's tags and their lifecycle, and the job queue's order."""

import queue as std_queue
import threading
import time
from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.auto_generation import AdaptationState
from propulse.domain.ids import uuid7
from propulse.domain.jobs import JobResult, JobSummary, NewJobEvent
from propulse.domain.offers import Offer
from propulse.domain.packages import PackageSnapshot
from propulse.domain.scorable import text_hash
from propulse.pipeline.job_queue import JobQueue
from propulse.pipeline.review_tags import UNREAD_EVENT, ReviewTags
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.jobs import MemoryJobs
from tests.fixtures.scoring import SEEN_AT, offer


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """One Offer, its jobs, Application and latest package, and its outcome under its key."""

    def __init__(self) -> None:
        self.offer = offer(4)
        self.jobs = MemoryJobs()
        self.application: Application | None = None
        self.package: PackageSnapshot | None = None
        self.state: AdaptationState = "adapted"
        self.reads = 0
        self.tags = ReviewTags(self.jobs, self._application, self._package, self._state)

    def _application(self, offer_id: UUID) -> Application | None:
        return self.application

    def _package(self, offer_id: UUID) -> PackageSnapshot | None:
        return self.package

    def _state(self, target: Offer) -> AdaptationState:
        self.reads += 1
        return self.state

    def finish(
        self, result: JobResult = "ok", *, automatic: bool = True, answers: JobResult = "ok"
    ) -> str:
        job, _ = self.jobs.start(
            self.offer.id,
            self.offer.display_no,
            force=False,
            actor="system" if automatic else "bruno",
            trigger="auto" if automatic else "manual",
            text_hash=text_hash(self.offer),
        )
        self.jobs.finish(
            job.id,
            NewJobEvent(stage="answers", status=answers, annotation="Answers drafted"),
            result=result,
            reason=None if result == "ok" else "LlmError",
            summary=JobSummary(answers=1, answers_result=answers),
        )
        return self.jobs.jobs[job.id].created_at

    def tag(self) -> str | None:
        return self.tags.tags([self.offer]).get(self.offer.id)


def _frozen(target: Offer, created_at: str) -> PackageSnapshot:
    return PackageSnapshot.model_construct(offer_id=target.id, created_at=created_at)


def _submitted(target: Offer) -> Application:
    return Application(
        id=uuid7(),
        offer_id=target.id,
        status=ApplicationStatus.SUBMITTED_MANUALLY,
        created_at=SEEN_AT,
    )


def test_an_automatic_job_that_ended_ok_reads_ready_to_review() -> None:
    rig = Rig()
    rig.finish()

    assert rig.tag() == "ready_to_review"


def test_every_tag_goes_once_the_package_is_copied_or_pre_filled() -> None:
    for result, state in (("ok", "adapted"), ("failed", "none")):
        rig = Rig()
        rig.state = state  # type: ignore[assignment]
        created = rig.finish(result)  # type: ignore[arg-type]
        rig.package = _frozen(rig.offer, "2026-09-01T00:00:00.000Z")  # before: still tagged
        assert rig.tag() is not None

        rig.package = _frozen(rig.offer, created)  # a copy or a pre-fill froze it since

        assert rig.tag() is None


def test_every_tag_goes_once_the_application_is_marked_submitted() -> None:
    rig = Rig()
    rig.finish("failed")
    rig.state = "none"
    assert rig.tag() == "generation_failed"

    rig.application = _submitted(rig.offer)

    assert rig.tag() is None


def test_every_tag_goes_once_the_text_changes() -> None:
    rig = Rig()
    rig.finish("failed")
    rig.state = "none"

    rig.offer = rig.offer.model_copy(update={"description": "A new posting text, pasted."})

    assert rig.tag() is None


def test_ready_goes_once_the_drafts_go_stale() -> None:
    rig = Rig()
    rig.finish()
    rig.state = "adapted_stale"

    assert rig.tag() is None


def test_failed_only_without_a_usable_adaptation_and_no_version_after_a_rejection() -> None:
    rig = Rig()
    rig.finish("failed")

    assert rig.tag() == "ready_to_review"  # an adaptation is current: usable
    rig.state = "rejected"
    assert rig.tag() == "no_version_kept"
    rig.state = "none"
    assert rig.tag() == "generation_failed"


def test_the_user_s_own_job_and_a_later_one_carry_no_tag() -> None:
    rig = Rig()
    rig.finish(automatic=False)
    assert rig.tag() is None

    rig.finish()
    rig.finish(automatic=False)
    assert rig.tag() is None


def test_an_unreadable_store_tags_nothing_and_says_so_once(sink: RecordingSink) -> None:
    rig = Rig()
    rig.finish()

    def broken(target: Offer) -> AdaptationState:
        raise StoreUnavailable("the store failed to read the adaptations")

    rig.tags = ReviewTags(rig.jobs, rig._application, rig._package, broken)

    for _ in range(3):  # three polls
        assert rig.tag() is None
    [entry] = sink.by_event(UNREAD_EVENT)
    assert entry.payload == {"error_type": "StoreUnavailable"}


# ------------------------------------------------------------------------------ the queue
def test_the_queue_serves_the_user_first_then_automatic_jobs_in_arrival_order() -> None:
    jobs = JobQueue()
    auto_a, auto_b, mine = uuid7(), uuid7(), uuid7()

    assert jobs.put(auto_a, automatic=True)
    assert jobs.put(auto_b, automatic=True)
    assert jobs.put(mine)
    assert not jobs.put(mine)

    assert [jobs.get(), jobs.get(), jobs.get()] == [mine, auto_a, auto_b]
    assert len(jobs) == 0


def test_a_moved_up_job_leaves_a_stale_entry_that_is_skipped() -> None:
    jobs = JobQueue()
    auto_a, auto_b = uuid7(), uuid7()
    jobs.put(auto_a, automatic=True)
    jobs.put(auto_b, automatic=True)

    assert jobs.put(auto_b)
    assert not jobs.put(auto_b, automatic=True)  # never moved down

    assert [jobs.get(), jobs.get()] == [auto_b, auto_a]
    with pytest.raises(std_queue.Empty):
        jobs.get()  # the stale entry was skipped: nothing remains


def test_a_get_skips_a_stale_entry_then_waits_again_bounded() -> None:
    jobs = JobQueue()
    job = uuid7()
    jobs.put(job, automatic=True)
    jobs.put(job)
    assert jobs.get(timeout=0.01) == job  # the moved-up entry
    started = time.monotonic()

    with pytest.raises(std_queue.Empty):
        jobs.get(timeout=0.05)  # the stale one is skipped, then the wait runs again

    assert time.monotonic() - started < 2.0


def test_clear_racing_put_never_loses_a_job_it_reports_waiting() -> None:
    jobs = JobQueue()
    ids = [uuid7() for _ in range(200)]

    def put_all() -> None:
        for job in ids:
            jobs.put(job)

    putter = threading.Thread(target=put_all)
    putter.start()
    for _ in range(50):
        jobs.clear()
    putter.join(5.0)

    waiting = len(jobs)
    got = []
    while True:
        try:
            got.append(jobs.get())
        except std_queue.Empty:
            break
    assert len(got) == waiting  # every job counted waiting can be taken
    assert all(jobs.put(job) for job in got)  # and taken jobs may be queued again
