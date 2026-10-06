"""One ``Pré-remplir`` press reads the form, then fills it (story 9.5): its pure rules.

A press composes 6.4's read and 6.5's fill in the container's pipeline: the companion protocol
stays ``status``, ``read_form`` and ``fill_form``, and one window is open at a time (AD-30,
ADR-0008 as amended on 2026-10-05). It ends in one of three :class:`PressResult` values:

- ``filled``: every asked question has a current draft, so the package was frozen or reused
  and the form filled (6.5's outcome);
- ``drafting``: questions have no current draft; nothing was frozen or filled, an answers-only
  job (9.2) drafts only those, and the press records which job drafts for which read
  (:class:`DraftingRecord`, append-only); the fill waits for Bruno's review and his next click;
- ``read_stopped``: the read ended with a status other than ``ok``, or stored nothing; the
  6.6 banner shows, nothing is filled.

:func:`drafting_state` is the server's one rule for which button the Brief shows (AD-17). The
step is ``fill`` (``Remplir le formulaire``, against the latest read, no re-read) only when the
press's OWN drafting job, recorded against the form's latest read, ended ``ok`` (or
``degraded`` with every asked question drafted) and its draft is still the current one, no
fill has used that read since, and the read is within the 30-day advice. Any other draft (a
full regeneration, a 9.2 regeneration, an overnight job) never switches the step. When that
job failed, the Brief says so, and the next press reuses that read (no new window) and drafts
again.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum, unique
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.answers import AnswerDraft
from propulse.domain.jobs import Job, JobStatus
from propulse.domain.prefill import DRIVER_BOUND_SECONDS, PREFILL_BOUND_SECONDS

READ_ADVICE_DAYS: Final = 30
"""How old a read may be before a new read is advised (the field panel's ``relire conseillé``):
past it, a press reads the form again first."""
READ_BOUND_SECONDS: Final = DRIVER_BOUND_SECONDS
"""The bound of the read within a press: the driver client's timeout."""
PRESS_MARGIN_SECONDS: Final = 20.0
"""The read's post-processing (its storage, the resolver) and the drafting job's start."""
PRESS_BOUND_SECONDS: Final = READ_BOUND_SECONDS + PREFILL_BOUND_SECONDS + PRESS_MARGIN_SECONDS
"""The bound of one press on the server, the read included; the app's timeout is set above."""
OK: Final = "ok"
DEGRADED: Final = "degraded"


@unique
class PrefillStep(StrEnum):
    """Which button the Brief shows, and what a press of it does."""

    READ_THEN_FILL = "read_then_fill"
    """``Pré-remplir``: read the form, then fill it when nothing is left to draft."""
    FILL = "fill"
    """``Remplir le formulaire``: fill against the latest read, after the new drafts' review."""


@unique
class PressResult(StrEnum):
    """How one press ended."""

    FILLED = "filled"
    DRAFTING = "drafting"
    READ_STOPPED = "read_stopped"


class PrefillReview(BaseModel):
    """The drafts the press's own job wrote, waiting for Bruno's review before the fill.

    Attributes:
        drafted: The labels of the questions that job drafted, in the form's order; never an
            answer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    drafted: tuple[str, ...] = Field(min_length=1)


class DraftingRecord(BaseModel):
    """A press's drafting stop, kept append-only: which job drafts for which read.

    Attributes:
        job_id: The answers-only job the press started.
        observed_at: The ``observed_at`` of the read whose questions it drafts.
        at: When the press stopped; UTC ISO-8601 with a trailing ``Z``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: UUID
    observed_at: str
    at: str


@dataclass(frozen=True)
class DraftingState:
    """Where a press's drafting stands, for the Brief and the next press.

    Attributes:
        step: Which button shows.
        review: The questions the press's job drafted, while the fill waits for them.
        failed: The press's job ended without a draft for every asked question: the Brief
            says so, and the next press reuses the read and drafts again.
    """

    step: PrefillStep = PrefillStep.READ_THEN_FILL
    review: PrefillReview | None = None
    failed: bool = False


NO_DRAFTING: Final = DraftingState()


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def read_is_fresh(read_at: str, now: datetime) -> bool:
    """Whether a read made at ``read_at`` is within the 30-day advice at ``now``.

    Raises:
        ValueError: ``read_at`` is not an ISO time.
    """
    return now - _at(read_at) <= timedelta(days=READ_ADVICE_DAYS)


def _written_by(record: DraftingRecord, draft: AnswerDraft | None) -> AnswerDraft | None:
    """``draft`` when the recorded job wrote it, else ``None``.

    The recorded job is the Offer's latest (the caller checks it), and one job of an Offer runs
    at a time: a draft stored after the press stopped can only be that job's.
    """
    if draft is None or _at(draft.created_at) < _at(record.at):
        return None
    return draft


def drafting_state(
    *,
    read_at: str | None,
    record: DraftingRecord | None,
    filled_at: str | None,
    job: Job | None,
    draft: AnswerDraft | None,
    complete: Callable[[], bool],
    now: datetime,
) -> DraftingState:
    """Which button shows, what to review, and whether the press's drafting failed.

    Args:
        read_at: The ``observed_at`` of the form's latest stored read; ``None`` before one.
        record: The Application's latest drafting record; ``None`` before one.
        filled_at: When the Application's latest pre-fill ended; ``None`` before one.
        job: The Offer's latest generation job: it must be the recorded one (a later job,
            of any kind, means the drafts are not the press's own any more).
        draft: The Offer's current answers draft.
        complete: Whether every asked question now has a current draft (read only when a
            ``degraded`` job must be judged).
        now: The current UTC time.

    Raises:
        ValueError: A stored time is not an ISO time (the caller falls back and records it).
    """
    if record is None or read_at is None or record.observed_at != read_at:
        return NO_DRAFTING
    if not read_is_fresh(read_at, now):
        return NO_DRAFTING
    if filled_at is not None and _at(filled_at) >= _at(record.at):
        return NO_DRAFTING  # a fill has used that read since the stop
    if job is None or job.id != record.job_id or job.status is not JobStatus.FINISHED:
        return NO_DRAFTING  # still drafting (the readiness says so), or another job since
    mine = _written_by(record, draft)
    done = mine is not None and (job.result == OK or (job.result == DEGRADED and complete()))
    if not done or mine is None:
        return DraftingState(failed=True)
    drafted = mine.drafted if mine.drafted is not None else tuple(a.field for a in mine.answers)
    review = PrefillReview(drafted=drafted) if drafted else None
    return DraftingState(step=PrefillStep.FILL, review=review)
