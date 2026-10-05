"""The generation jobs port (story 3.7): jobs, one in flight per Offer, and their events.

Events are append-only and numbered from 1 per job. Every write commits before it returns, so
an event is durable before anything publishes it; a job's terminal event and its ``finished``
status commit together.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.jobs import (
    FULL,
    Job,
    JobEvent,
    JobResult,
    JobScope,
    JobSnapshot,
    JobStatus,
    JobSummary,
    NewJobEvent,
)


class JobRepository(Protocol):
    """The generation jobs and their append-only events."""

    def start(
        self, offer_id: UUID, display_no: int, *, force: bool, scope: JobScope = FULL
    ) -> tuple[Job, bool]:
        """Create a ``queued`` job of ``scope`` for the Offer, or return the one in flight.

        The job in flight is returned whatever its scope (story 9.2: one in flight per Offer).

        Returns:
            The job, and whether this call created it.

        Raises:
            StoreError: The store could not be read or written; nothing was created.
        """
        ...

    def append(
        self, job_id: UUID, event: NewJobEvent, *, status: JobStatus | None = None
    ) -> JobEvent:
        """Append ``event`` as the job's next one, and set its status when given, together.

        Raises:
            StoreError: The job is unknown or finished, or the store failed; nothing changed.
        """
        ...

    def requeue(self, job_id: UUID, event: NewJobEvent) -> JobEvent:
        """Append ``event``, then put the job back to ``queued``, marked resumed, together.

        Raises:
            StoreError: The job is unknown or finished, or the store failed; nothing changed.
        """
        ...

    def finish(
        self,
        job_id: UUID,
        event: NewJobEvent,
        *,
        result: JobResult,
        reason: str | None,
        summary: JobSummary,
    ) -> JobEvent:
        """Append the last stage's terminal ``event`` and finish the job with it, together.

        Raises:
            StoreError: The job is unknown or finished, or the store failed; nothing changed.
        """
        ...

    def get(self, job_id: UUID) -> Job | None:
        """The job, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def snapshot(self, job_id: UUID) -> JobSnapshot | None:
        """The job and all its events, read in one transaction, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def events_after(self, job_id: UUID, seq: int) -> tuple[JobEvent, ...]:
        """The job's events numbered above ``seq``, in order.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def latest_for_offer(self, offer_id: UUID) -> Job | None:
        """The Offer's most recent job, whatever its status, or ``None`` without one.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def unfinished(self) -> tuple[Job, ...]:
        """Every job ``queued`` or ``running``, oldest first.

        Raises:
            StoreError: The store could not be read.
        """
        ...
