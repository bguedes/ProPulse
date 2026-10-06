"""Generation jobs and their events (story 3.7): a generation started at once, followed live.

A :class:`Job` belongs to one Offer and runs the fixed, ordered stages of its scope one at a
time (story 9.2, :func:`stages_of`): ``full`` runs :data:`STAGES`, the CV adaptation then the
answers; ``answers`` runs the answers stage only, against the stored adaptation. Its
:class:`JobStatus` is ``queued`` until the worker takes it, ``running`` while a stage runs, and
``finished`` once the last stage ran or one did not end ``ok``: its ``result`` and ``reason``
are its first stage's (the CV adaptation's for a ``full`` job); how a later stage ended is in its
summary (``answers_result``, ``answers_reason``). At most one job per Offer, of either scope, is
``queued`` or ``running``.

Each :class:`JobEvent` is one line of the job's progress, append-only, numbered from 1 per job:
a ``running`` event when a stage starts, ``running`` progress events while it runs, and one
terminal event (``ok``, ``degraded`` or ``failed``) when it ends. An event's ``annotation`` is a
short English line naming codes and counts only: never CV text, Offer text, a claim or a
keyword.

:class:`JobSummary` holds what the result line needs, each stage setting its own counts (whether
the CV adaptation was a stored one, its flag counts, and the drafted answers' counts): counts
only, never a text.
"""

from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

type StageName = Literal["adapt", "answers"]
type EventStatus = Literal["running", "ok", "degraded", "failed"]
type JobResult = Literal["ok", "degraded", "failed"]
type JobScope = Literal["full", "answers"]
"""What a job redoes (story 9.2): ``full`` the CV and the answers, ``answers`` the answers only."""
type JobActor = Literal["bruno", "system"]
"""Who started a job (story 9.4): Bruno's click, or the scheduled run."""
type JobTrigger = Literal["manual", "auto"]
"""How it started (story 9.4): ``manual`` on Bruno's action, ``auto`` after a Watcher run."""

STAGES: Final[tuple[StageName, ...]] = ("adapt", "answers")
"""The stages a ``full`` job runs, in order: the CV adaptation, then the drafted answers (3.8)."""
FULL: Final[JobScope] = "full"
ANSWERS_ONLY: Final[JobScope] = "answers"
MANUAL: Final[JobTrigger] = "manual"
AUTO: Final[JobTrigger] = "auto"
SCOPE_STAGES: Final[dict[JobScope, tuple[StageName, ...]]] = {
    FULL: STAGES,
    ANSWERS_ONLY: ("answers",),
}


def stages_of(scope: JobScope) -> tuple[StageName, ...]:
    """The stages a job of ``scope`` runs, in order."""
    return SCOPE_STAGES[scope]


RUNNING: Final[EventStatus] = "running"
MAX_ANNOTATION_LENGTH: Final = 2000
RESUMED_ANNOTATION: Final = "Resumed after a restart"
WAITING_ANNOTATION: Final = "Waiting for the models"
JOINED_ANNOTATION: Final = "Joined by your request: this job is yours now"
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
    """What the result line needs: counts and flags only, each stage setting its own.

    Attributes:
        cache_hit: The CV adaptation returned a stored result without a model call.
        tone_flags: How many tone violations the adapted CV carries.
        keyword_flags: How many matched keywords its opening lacks.
        answers: How many open questions got a drafted answer (story 3.8).
        answer_flags: How many of those answers carry a tone, language or claim flag.
        answers_unchecked: How many of those answers the claim check did not read (its
            extractor call failed or was refused): drafted and stored, not checked.
        answers_drafted: How many of those answers this job drafted (story 9.2); the rest were
            kept from an earlier draft, by an answers-only job, or are a stored result.
        answers_kept: How many of those answers this job kept as they were.
        answer_flags_new: How many of the answers this job drafted carry a flag; kept ones
            keep theirs, counted in ``answer_flags``.
        answers_result: How the answers stage ended; ``None`` when it did not run. The job's
            own result stays the CV adaptation's, so a drafting failure never hides the package.
        answers_reason: Why the answers stage did not end ``ok``; ``None`` otherwise.
        cost_capped: The cost cap refused one of the job's calls, in any stage (story 9.4): a
            structured mark, never read from a reason.
        adapt_rejected: Every CV adaptation attempt failed a blocking gate, the rejection stored
            (story 9.4): the job generated, with no version kept.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    cache_hit: bool = False
    tone_flags: int = Field(default=0, ge=0)
    keyword_flags: int = Field(default=0, ge=0)
    answers: int = Field(default=0, ge=0)
    answer_flags: int = Field(default=0, ge=0)
    answers_unchecked: int = Field(default=0, ge=0)
    answers_drafted: int = Field(default=0, ge=0)
    answers_kept: int = Field(default=0, ge=0)
    answer_flags_new: int = Field(default=0, ge=0)
    answers_result: JobResult | None = None
    answers_reason: str | None = None
    cost_capped: bool = False
    adapt_rejected: bool = False

    def merged(self, later: "JobSummary") -> "JobSummary":
        """This summary with the counts ``later`` sets (its non-default fields) over it."""
        return self.model_copy(update=later.model_dump(exclude_defaults=True))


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
        scope: ``full`` (the CV, then the answers) or ``answers`` (the answers only, story 9.2).
        resumed: It was requeued after a restart; it runs as asked, ``force`` included.
        actor: Who started it (story 9.4): ``bruno``, or ``system`` for an automatic job.
        trigger: ``manual`` on Bruno's action, ``auto`` when the scheduled run queued it.
        text_hash: The hash of the Offer's text when it was created
            (:func:`propulse.domain.scorable.text_hash`), so an automatic job never runs twice
            for the same text; ``None`` on a job stored before story 9.4.
        joined_at: When Bruno joined this automatic job in flight; from then on it counts
            as his (its owner, its priority, the tags and the cap); ``None`` otherwise.
        status: Where it stands.
        result: How it ended, once ``finished``: its first stage's status (the CV
            adaptation's for a ``full`` job, the answers stage's for an ``answers`` one).
        reason: Why it is not ``ok``, once finished; ``None`` when ``ok``.
        summary: The stages' counts, once finished.
        created_at: When it was created.
        finished_at: When it finished, once it did.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    offer_id: UUID
    display_no: int = Field(ge=1)
    force: bool = False
    scope: JobScope = FULL
    resumed: bool = False
    actor: JobActor = "bruno"
    trigger: JobTrigger = MANUAL
    text_hash: str | None = None
    joined_at: str | None = None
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

    @property
    def automatic(self) -> bool:
        """Whether the scheduled run queued it and Bruno has not joined it (story 9.4)."""
        return self.trigger == AUTO and self.joined_at is None

    @property
    def owner(self) -> JobActor:
        """Whose job it counts as: Bruno's once he joined it, else its actor's."""
        return "bruno" if self.joined_at is not None else self.actor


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
        scope: What it redoes (story 9.2).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: UUID
    status: JobStatus
    result: JobResult | None = None
    scope: JobScope = FULL

    @classmethod
    def of(cls, job: Job) -> "OfferJob":
        """The Offer-detail form of ``job``."""
        return cls(job_id=job.id, status=job.status, result=job.result, scope=job.scope)


class JobStarted(BaseModel):
    """What starting a job answers.

    Attributes:
        job_id: The job's id: the new one, or the one already in flight for the Offer.
        created: Whether this request created it.
        display_no: The Offer's number.
        force_ignored: ``force`` was asked, but the job already in flight it joined is not
            forced.
        scope: The scope of the job answered: the one asked when created, else the scope of
            the job already in flight (story 9.2).
        joined: The job answered was an automatic one in flight, now Bruno's (story 9.4).
        queued_after: His request differs from it (``force``, or another scope): it runs
            right after that job ends (story 9.4).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: UUID
    created: bool
    display_no: int
    force_ignored: bool = False
    scope: JobScope = FULL
    joined: bool = False
    queued_after: bool = False
