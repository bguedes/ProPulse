"""The generation jobs store: ``generation_jobs`` and ``job_events`` (story 3.7).

:class:`StoreJobs` implements :class:`propulse.ports.jobs.JobRepository` on the domain unit of
work. Every write takes the write lock first (``BEGIN IMMEDIATE``) and commits before it
returns, so an event is durable before anything publishes it. An event's ``seq`` is the job's
highest plus one, read under that lock; ``job_events`` is append-only (migration ``0019``
triggers), and its ``(job_id, seq)`` is unique. At most one job per Offer is in flight: the
partial unique index of ``0019`` holds it, and :meth:`StoreJobs.start` reads the in-flight job
under the lock before creating one, whatever its scope (``0036``, story 9.2). A job records who
started it, how, and the hash of its Offer's text (``0038``, story 9.4).
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ForeignKey, Integer, Select, Text, func, select
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.jobs import (
    AUTO,
    FULL,
    IN_FLIGHT,
    MANUAL,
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
from propulse.ports.jobs import JobRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the generation jobs"
_WRITE_FAILED: Final = "the store failed to write the generation job"
_ROW_INVALID: Final = "a generation_jobs or job_events row could not be read back"
_NOT_IN_FLIGHT: Final = "the generation job is unknown or already finished"
_IN_FLIGHT_VALUES: Final = tuple(status.value for status in IN_FLIGHT)
_CHUNK: Final = 500
"""Ids per ``IN`` list: below SQLite's bound-parameter limit."""


class JobRow(StoreBase):
    """One ``generation_jobs`` row."""

    __tablename__ = "generation_jobs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    display_no: Mapped[int] = mapped_column(Integer)
    force: Mapped[int] = mapped_column(Integer)
    scope: Mapped[str] = mapped_column(Text, default="full")
    resumed: Mapped[int] = mapped_column(Integer, default=0)
    actor: Mapped[str] = mapped_column(Text, default="bruno")
    trigger: Mapped[str] = mapped_column(Text, default=MANUAL)
    text_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    joined_at: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[str] = mapped_column(Text)
    finished_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class JobEventRow(StoreBase):
    """One ``job_events`` row."""

    __tablename__ = "job_events"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    job_id: Mapped[str] = mapped_column(Text, ForeignKey("generation_jobs.id"))
    seq: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    annotation: Mapped[str] = mapped_column(Text)
    at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_job(row: JobRow) -> Job:
    """Rebuild the stored job from ``row``.

    Raises:
        StoreError: The row does not hold a valid job. The message names no content.
    """
    try:
        return Job(
            id=UUID(row.id),
            offer_id=UUID(row.offer_id),
            display_no=row.display_no,
            force=bool(row.force),
            scope=row.scope,  # validated by the model
            resumed=bool(row.resumed),
            actor=row.actor,  # validated by the model
            trigger=row.trigger,  # validated by the model
            text_hash=row.text_hash,
            joined_at=row.joined_at,
            status=JobStatus(row.status),
            result=row.result,  # validated by the model
            reason=row.reason,
            summary=JobSummary.model_validate_json(row.summary),
            created_at=row.created_at,
            finished_at=row.finished_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def to_event(row: JobEventRow) -> JobEvent:
    """Rebuild the stored event from ``row``.

    Raises:
        StoreError: The row does not hold a valid event. The message names no content.
    """
    try:
        return JobEvent(
            seq=row.seq,
            stage=row.stage,  # validated by the model
            status=row.status,  # validated by the model
            annotation=row.annotation,
            at=row.at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


class StoreJobs:
    """Creates generation jobs, appends their events and reads them back."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``, ``at`` and ``finished_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def start(  # noqa: PLR0913 - the job's whole row
        self,
        offer_id: UUID,
        display_no: int,
        *,
        force: bool,
        scope: JobScope = FULL,
        actor: JobActor = "bruno",
        trigger: JobTrigger = MANUAL,
        text_hash: str | None = None,
    ) -> tuple[Job, bool]:
        """Create a ``queued`` job of ``scope`` for the Offer, or return the one in flight.

        The job in flight is returned whatever its scope (story 9.2) or its trigger (9.4).

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was created.
        """
        with self._writing() as session:
            found = session.scalars(self._in_flight(offer_id)).first()
            if found is not None:
                return to_job(found), False
            row = JobRow(
                id=str(uuid7()),
                offer_id=str(offer_id),
                display_no=display_no,
                force=int(force),
                scope=scope,
                resumed=0,
                actor=actor,
                trigger=trigger,
                text_hash=text_hash,
                status=JobStatus.QUEUED.value,
                summary=JobSummary().model_dump_json(),
                created_at=format_timestamp(self._clock()),
            )
            session.add(row)
            session.flush()
            return to_job(row), True

    def append(
        self, job_id: UUID, event: NewJobEvent, *, status: JobStatus | None = None
    ) -> JobEvent:
        """Append ``event`` as the job's next one, and set its status when given, together.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: The job is unknown or finished, or any other failure; nothing changed.
        """
        with self._writing() as session:
            row = self._open_job(session, job_id)
            if status is not None:
                row.status = status.value
            return self._add_event(session, job_id, event)

    def join(self, job_id: UUID, event: NewJobEvent) -> Job:
        """Mark the job in flight joined by Bruno, once, and append ``event``, together.

        A job already joined keeps its first ``joined_at``; the event is still appended.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: The job is unknown or finished, or any other failure; nothing changed.
        """
        with self._writing() as session:
            row = self._open_job(session, job_id)
            stored = self._add_event(session, job_id, event)
            if row.joined_at is None:
                row.joined_at = stored.at
            session.flush()
            return to_job(row)

    def requeue(self, job_id: UUID, event: NewJobEvent) -> JobEvent:
        """Append ``event``, then put the job back to ``queued``, marked resumed, together.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: The job is unknown or finished, or any other failure; nothing changed.
        """
        with self._writing() as session:
            row = self._open_job(session, job_id)
            row.status = JobStatus.QUEUED.value
            row.resumed = 1
            return self._add_event(session, job_id, event)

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
            StoreUnavailable: The database could not be written.
            StoreError: The job is unknown or finished, or any other failure; nothing changed.
        """
        with self._writing() as session:
            row = self._open_job(session, job_id)
            stored = self._add_event(session, job_id, event)
            row.status = JobStatus.FINISHED.value
            row.result = result
            row.reason = reason
            row.summary = summary.model_dump_json()
            row.finished_at = stored.at
            return stored

    def get(self, job_id: UUID) -> Job | None:
        """The job, or ``None``."""
        with self._reading() as session:
            row = session.get(JobRow, str(job_id))
            return None if row is None else to_job(row)

    def snapshot(self, job_id: UUID) -> JobSnapshot | None:
        """The job and all its events, read in one transaction, or ``None``."""
        with self._reading() as session:
            row = session.get(JobRow, str(job_id))
            if row is None:
                return None
            events = self._events(session, job_id, 0)
            return JobSnapshot(job=to_job(row), events=events)

    def events_after(self, job_id: UUID, seq: int) -> tuple[JobEvent, ...]:
        """The job's events numbered above ``seq``, in order."""
        with self._reading() as session:
            return self._events(session, job_id, seq)

    def latest_for_offer(self, offer_id: UUID) -> Job | None:
        """The Offer's most recent job, whatever its status, or ``None`` without one."""
        statement = (
            select(JobRow)
            .where(JobRow.offer_id == str(offer_id))
            .order_by(JobRow.created_at.desc(), JobRow.id.desc())
            .limit(1)
        )
        with self._reading() as session:
            row = session.scalars(statement).first()
            return None if row is None else to_job(row)

    def latest_for_offers(self, offer_ids: Iterable[UUID]) -> Mapping[UUID, Job]:
        """Each given Offer's most recent job, by Offer id; an Offer without one is absent."""
        found: dict[UUID, Job] = {}
        with self._reading() as session:
            for chunk in _chunks(offer_ids):
                statement = (
                    select(JobRow)
                    .where(JobRow.offer_id.in_(chunk))
                    .order_by(JobRow.created_at, JobRow.id)
                )
                for row in session.scalars(statement):  # the last one wins
                    job = to_job(row)
                    found[job.offer_id] = job
        return found

    def jobs_for_offers(self, offer_ids: Iterable[UUID]) -> Mapping[UUID, tuple[Job, ...]]:
        """Every job of each given Offer, oldest first; an Offer without a job is absent."""
        found: dict[UUID, tuple[Job, ...]] = {}
        with self._reading() as session:
            for chunk in _chunks(offer_ids):
                statement = (
                    select(JobRow)
                    .where(JobRow.offer_id.in_(chunk))
                    .order_by(JobRow.created_at, JobRow.id)
                )
                for row in session.scalars(statement):
                    job = to_job(row)
                    found[job.offer_id] = (*found.get(job.offer_id, ()), job)
        return found

    def automatic_finished_since(self, since: str) -> tuple[Job, ...]:
        """Every automatic job not joined, finished at or after ``since`` (UTC), oldest first."""
        statement = (
            select(JobRow)
            .where(
                JobRow.trigger == AUTO,
                JobRow.joined_at.is_(None),
                JobRow.status == JobStatus.FINISHED.value,
                JobRow.finished_at >= since,
            )
            .order_by(JobRow.finished_at, JobRow.id)
        )
        with self._reading() as session:
            return tuple(to_job(row) for row in session.scalars(statement))

    def unfinished(self) -> tuple[Job, ...]:
        """Every job ``queued`` or ``running``, oldest first."""
        statement = (
            select(JobRow)
            .where(JobRow.status.in_(_IN_FLIGHT_VALUES))
            .order_by(JobRow.created_at, JobRow.id)
        )
        with self._reading() as session:
            return tuple(to_job(row) for row in session.scalars(statement))

    @staticmethod
    def _in_flight(offer_id: UUID) -> Select[tuple[JobRow]]:
        return select(JobRow).where(
            JobRow.offer_id == str(offer_id), JobRow.status.in_(_IN_FLIGHT_VALUES)
        )

    @staticmethod
    def _open_job(session: Session, job_id: UUID) -> JobRow:
        """The job's row, still in flight.

        Raises:
            StoreError: The job is unknown or finished.
        """
        row = session.get(JobRow, str(job_id))
        if row is None or row.status not in _IN_FLIGHT_VALUES:
            raise StoreError(_NOT_IN_FLIGHT)
        return row

    def _add_event(self, session: Session, job_id: UUID, event: NewJobEvent) -> JobEvent:
        last = session.scalar(
            select(func.max(JobEventRow.seq)).where(JobEventRow.job_id == str(job_id))
        )
        row = JobEventRow(
            id=str(uuid7()),
            job_id=str(job_id),
            seq=(last or 0) + 1,
            stage=event.stage,
            status=event.status,
            annotation=event.annotation,
            at=format_timestamp(self._clock()),
        )
        session.add(row)
        session.flush()
        return to_event(row)

    @staticmethod
    def _events(session: Session, job_id: UUID, seq: int) -> tuple[JobEvent, ...]:
        statement = (
            select(JobEventRow)
            .where(JobEventRow.job_id == str(job_id), JobEventRow.seq > seq)
            .order_by(JobEventRow.seq)
        )
        return tuple(to_event(row) for row in session.scalars(statement))

    @contextmanager
    def _writing(self) -> Iterator[Session]:
        """A unit of work holding the write lock, committed when the block returns.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was committed.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                yield uow.session
                uow.commit()
        except StoreError:
            raise
        except IntegrityError as err:
            raise StoreError(_WRITE_FAILED) from err
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    @contextmanager
    def _reading(self) -> Iterator[Session]:
        """A unit of work for reads, rolled back when the block returns.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                yield uow.session
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


def _chunks(offer_ids: Iterable[UUID]) -> Iterator[list[str]]:
    wanted = [str(offer_id) for offer_id in dict.fromkeys(offer_ids)]
    for start in range(0, len(wanted), _CHUNK):
        yield wanted[start : start + _CHUNK]


# mypy --strict checks here that the store satisfies the port.
_JOBS_PORT: Final[type[JobRepository]] = StoreJobs
