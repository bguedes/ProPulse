"""Generation jobs and their events (story 3.7): a generation started at once, followed live.

A :class:`Job` belongs to one Offer and runs the fixed, ordered :data:`STAGES` one at a time.
Its :class:`JobStatus` is ``queued`` until the worker takes it, ``running`` while a stage runs,
and ``finished`` once the last stage ran or one did not end ``ok``: its ``result`` and
``reason`` are then that stage's. At most one job per Offer is ``queued`` or ``running``.

Each :class:`JobEvent` is one line of the job's progress, append-only, numbered from 1 per job:
a ``running`` event when a stage starts, ``running`` progress events while it runs, and one
terminal event (``ok``, ``degraded`` or ``failed``) when it ends. An event's ``annotation`` is a
short English line naming codes and counts only: never CV text, Offer text, a claim or a
keyword.

:class:`JobSummary` holds what the last stage's result line needs (whether the result was a
stored one and its flag counts): counts only, never a text.
"""

from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

type StageName = Literal["adapt"]
type EventStatus = Literal["running", "ok", "degraded", "failed"]
type JobResult = Literal["ok", "degraded", "failed"]

STAGES: Final[tuple[StageName, ...]] = ("adapt",)
"""The stages every job runs, in order; story 3.8 adds ``answers``."""
RUNNING: Final[EventStatus] = "running"
MAX_ANNOTATION_LENGTH: Final = 2000
RESUMED_ANNOTATION: Final = "Resumed after a restart"
WAITING_ANNOTATION: Final = "Waiting for the models"
CLIPPED: Final = "…"


def clip(annotation: str) -> str:
    """``annotation`` cut to :data:`MAX_ANNOTATION_LENGTH` characters, an ellipsis ending it."""
    if len(annotation) <= MAX_ANNOTATION_LENGTH:
        return annotation
    return annotation[: MAX_ANNOTATION_LENGTH - len(CLIPPED)] + CLIPPED


class JobStatus(StrEnum):
    """Where a job stands."""

    QUEUED = "queued"
    RUNNING = "running"
    FINISHED = "finished"


IN_FLIGHT: Final = frozenset({JobStatus.QUEUED, JobStatus.RUNNING})
"""The statuses of a job not finished yet; one per Offer at most."""


class JobSummary(BaseModel):
    """What the last stage's result line needs: counts and flags only.

    Attributes:
        cache_hit: The stage returned a stored result without a model call.
        tone_flags: How many tone violations the adapted CV carries.
        keyword_flags: How many matched keywords its opening lacks.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cache_hit: bool = False
    tone_flags: int = Field(default=0, ge=0)
    keyword_flags: int = Field(default=0, ge=0)


class NewJobEvent(BaseModel):
    """An event to append; the store numbers and dates it.

    Attributes:
        stage: The stage it is about.
        status: ``running`` while the stage runs, else how it ended.
        annotation: The short English line for the live region; codes and counts only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: StageName
    status: EventStatus
    annotation: str = Field(min_length=1, max_length=MAX_ANNOTATION_LENGTH)


class JobEvent(NewJobEvent):
    """A stored event.

    Attributes:
        seq: Its number in the job, from 1.
        at: When it was stored; UTC ISO-8601 with a trailing ``Z``.
    """

    seq: int = Field(ge=1)
    at: str


class Job(BaseModel):
    """A stored generation job.

    Attributes:
        id: Its UUIDv7.
        offer_id: The Offer it generates for.
        display_no: That Offer's number, for the annotations and the page.
        force: Call the models even for inputs already generated.
        resumed: It was requeued after a restart; it runs as asked, ``force`` included.
        status: Where it stands.
        result: How it ended, once ``finished``: the last stage's status.
        reason: Why it is not ``ok``, once finished; ``None`` when ``ok``.
        summary: The last stage's counts, once finished.
        created_at: When it was created.
        finished_at: When it finished, once it did.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    offer_id: UUID
    display_no: int = Field(ge=1)
    force: bool = False
    resumed: bool = False
    status: JobStatus
    result: JobResult | None = None
    reason: str | None = None
    summary: JobSummary = JobSummary()
    created_at: str
    finished_at: str | None = None

    @property
    def in_flight(self) -> bool:
        """Whether the job is ``queued`` or ``running``."""
        return self.status in IN_FLIGHT


class JobSnapshot(BaseModel):
    """A job and every event it has, read at one moment.

    Attributes:
        job: The job.
        events: Its events, by ``seq``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job: Job
    events: tuple[JobEvent, ...] = ()


class OfferJob(BaseModel):
    """An Offer's latest job, as its detail carries it (story 3.7B).

    Attributes:
        job_id: The job's id.
        status: Where it stands.
        result: How it ended, once finished.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: UUID
    status: JobStatus
    result: JobResult | None = None

    @classmethod
    def of(cls, job: Job) -> "OfferJob":
        """The Offer-detail form of ``job``."""
        return cls(job_id=job.id, status=job.status, result=job.result)


class JobStarted(BaseModel):
    """What starting a job answers.

    Attributes:
        job_id: The job's id: the new one, or the one already in flight for the Offer.
        created: Whether this request created it.
        display_no: The Offer's number.
        force_ignored: ``force`` was asked, but the job already in flight it joined is not
            forced.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: UUID
    created: bool
    display_no: int
    force_ignored: bool = False
