"""An in-memory generation job store (story 3.7), with the store's rules: one job in flight per
Offer, events numbered from 1 and never changed, and a finished job closed to writes."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from propulse.domain.ids import uuid7
from propulse.domain.jobs import (
    Job,
    JobEvent,
    JobResult,
    JobScope,
    JobSnapshot,
    JobStatus,
    JobSummary,
    NewJobEvent,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable

START = datetime(2026, 9, 29, 8, 0, tzinfo=UTC)


class MemoryJobs:
    """An in-memory :class:`JobRepository`; ``fail_appends`` makes every append raise.

    ``fail_latest`` makes ``latest_for_offer`` raise ``StoreUnavailable``.
    """

    def __init__(self) -> None:
        self.jobs: dict[UUID, Job] = {}
        self.events: dict[UUID, list[JobEvent]] = {}
        self.fail_appends = False
        self.fail_latest = False
        self._tick = 0

    def _now(self) -> str:
        self._tick += 1
        return format_timestamp(START + timedelta(milliseconds=self._tick))

    def start(
        self, offer_id: UUID, display_no: int, *, force: bool, scope: JobScope = "full"
    ) -> tuple[Job, bool]:
        for job in self.jobs.values():
            if job.offer_id == offer_id and job.in_flight:
                return job, False
        job = Job(
            id=uuid7(),
            offer_id=offer_id,
            display_no=display_no,
            force=force,
            scope=scope,
            status=JobStatus.QUEUED,
            created_at=self._now(),
        )
        self.jobs = {**self.jobs, job.id: job}
        self.events = {**self.events, job.id: []}
        return job, True

    def _open(self, job_id: UUID) -> Job:
        job = self.jobs.get(job_id)
        if job is None or not job.in_flight:
            raise StoreError("the generation job is unknown or already finished")
        return job

    def _add(self, job_id: UUID, event: NewJobEvent) -> JobEvent:
        if self.fail_appends:
            raise StoreError("the store failed to write the generation job")
        stored = JobEvent(**event.model_dump(), seq=len(self.events[job_id]) + 1, at=self._now())
        self.events = {**self.events, job_id: [*self.events[job_id], stored]}
        return stored

    def _update(self, job: Job, **changes: object) -> None:
        self.jobs = {**self.jobs, job.id: job.model_copy(update=changes)}

    def append(
        self, job_id: UUID, event: NewJobEvent, *, status: JobStatus | None = None
    ) -> JobEvent:
        job = self._open(job_id)
        stored = self._add(job_id, event)
        if status is not None:
            self._update(job, status=status)
        return stored

    def requeue(self, job_id: UUID, event: NewJobEvent) -> JobEvent:
        job = self._open(job_id)
        stored = self._add(job_id, event)
        self._update(job, status=JobStatus.QUEUED, resumed=True)
        return stored

    def finish(
        self,
        job_id: UUID,
        event: NewJobEvent,
        *,
        result: JobResult,
        reason: str | None,
        summary: JobSummary,
    ) -> JobEvent:
        job = self._open(job_id)
        stored = self._add(job_id, event)
        self._update(
            job,
            status=JobStatus.FINISHED,
            result=result,
            reason=reason,
            summary=summary,
            finished_at=stored.at,
        )
        return stored

    def get(self, job_id: UUID) -> Job | None:
        return self.jobs.get(job_id)

    def snapshot(self, job_id: UUID) -> JobSnapshot | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        return JobSnapshot(job=job, events=tuple(self.events[job_id]))

    def events_after(self, job_id: UUID, seq: int) -> tuple[JobEvent, ...]:
        return tuple(event for event in self.events.get(job_id, []) if event.seq > seq)

    def latest_for_offer(self, offer_id: UUID) -> Job | None:
        if self.fail_latest:
            raise StoreUnavailable("the store failed to read the generation jobs")
        mine = [job for job in self.jobs.values() if job.offer_id == offer_id]
        return max(mine, key=lambda job: (job.created_at, job.id)) if mine else None

    def unfinished(self) -> tuple[Job, ...]:
        return tuple(job for job in self.jobs.values() if job.in_flight)

    def annotations(self, job_id: UUID) -> list[str]:
        return [event.annotation for event in self.events[job_id]]
