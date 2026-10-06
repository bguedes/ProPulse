"""An in-memory generation job store (story 3.7), with the store's rules: one job in flight per
Offer, events numbered from 1 and never changed, and a finished job closed to writes."""

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID

from propulse.domain.ids import uuid7
from propulse.domain.jobs import (
    Job,
    JobActor,
    JobEvent,
    JobResult,
    JobScope,
    JobSnapshot,
    JobStatus,
    JobSummary,
    JobTrigger,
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

    def start(  # noqa: PLR0913 - the port's signature
        self,
        offer_id: UUID,
        display_no: int,
        *,
        force: bool,
        scope: JobScope = "full",
        actor: JobActor = "bruno",
        trigger: JobTrigger = "manual",
        text_hash: str | None = None,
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
            actor=actor,
            trigger=trigger,
            text_hash=text_hash,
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

    def join(self, job_id: UUID, event: NewJobEvent) -> Job:
        job = self._open(job_id)
        stored = self._add(job_id, event)
        if job.joined_at is None:
            self._update(job, joined_at=stored.at)
        return self.jobs[job_id]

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

    def latest_for_offers(self, offer_ids: Iterable[UUID]) -> Mapping[UUID, Job]:
        found = {offer_id: self.latest_for_offer(offer_id) for offer_id in offer_ids}
        return {offer_id: job for offer_id, job in found.items() if job is not None}

    def jobs_for_offers(self, offer_ids: Iterable[UUID]) -> Mapping[UUID, tuple[Job, ...]]:
        wanted = set(offer_ids)
        ordered = sorted(self.jobs.values(), key=lambda job: (job.created_at, job.id))
        found: dict[UUID, tuple[Job, ...]] = {}
        for job in ordered:
            if job.offer_id in wanted:
                found[job.offer_id] = (*found.get(job.offer_id, ()), job)
        return found

    def automatic_finished_since(self, since: str) -> tuple[Job, ...]:
        done = [
            job
            for job in self.jobs.values()
            if job.automatic and job.finished_at is not None and job.finished_at >= since
        ]
        return tuple(sorted(done, key=lambda job: (job.finished_at or "", job.id)))

    def unfinished(self) -> tuple[Job, ...]:
        return tuple(job for job in self.jobs.values() if job.in_flight)

    def annotations(self, job_id: UUID) -> list[str]:
        return [event.annotation for event in self.events[job_id]]
