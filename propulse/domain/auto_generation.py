"""Overnight generation (story 9.4): which Offers a Watcher run generates, and the row's tag.

After each Watcher run settles (a scheduled one, or the catch-up at boot), every hydrated Offer
whose Score is current for its text and at or above the threshold, with no Application past
``identified``, is a :class:`AutoCandidate`. It counts as ``generated`` for its text
(:func:`text_generated`) once a job of that text is in flight, ended ``ok``, or ended with every
attempt rejected by a blocking gate (no version kept); a job that failed for an infrastructure
reason (a model unreachable, the store) is retried at the next run, at most
:data:`MAX_AUTO_ATTEMPTS` times per text; one the cost cap refused is retried once the pause
lifts, and never counted. A job stored before story 9.4 has no text hash: it matches when it
was created after the text was first scored, so nothing is generated twice
(:func:`job_for_text`).

:func:`plan_auto` decides, in one pure step, which candidates are queued and why each other one
is skipped, by a closed :data:`AutoSkip` reason, best Score first, at most the run's budget.
:func:`cap_paused` decides the cost pause: a cap refusal of an automatic job this UTC month
pauses the feature until the month changes or the cap is raised above the spend; with hosted
roles opted in, a month-to-date spend within :data:`CAP_MARGIN_PARTS`-th of the cap pauses it
before any job is queued.

:func:`review_tag` derives the morning list's tag from the Offer's latest job, on the server
(AD-17). Nothing here reads or writes a store.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.jobs import Job

type AutoSkip = Literal[
    "disabled", "already_generated", "hosted_role", "cost_cap_month", "limit_reached"
]
"""Why an eligible Offer got no automatic job by the plan; closed."""
SKIP_REASONS: Final[tuple[AutoSkip, ...]] = (
    "disabled",
    "already_generated",
    "hosted_role",
    "cost_cap_month",
    "limit_reached",
)
type AutoReview = Literal[
    "ready_to_review",
    "ready_to_check",
    "ready_unchecked_answers",
    "no_version_kept",
    "generation_failed",
]
"""The morning list's tag of an Offer an automatic job generated (story 9.4)."""
type AdaptationState = Literal["adapted", "adapted_stale", "rejected", "none"]
"""The Offer's outcome under the current key: an adaptation whose answers are current, one whose
answers went stale, a rejection, or nothing."""
type PauseKind = Literal["hosted_role", "cost_cap_month"]
DEFAULT_AUTO_THRESHOLD: Final = 70
DEFAULT_AUTO_MAX_PER_RUN: Final = 10
MAX_AUTO_PER_RUN: Final = 100
MAX_AUTO_ATTEMPTS: Final = 2
"""How many jobs of one text may fail for an infrastructure reason before the runs stop."""
CAP_MARGIN_PARTS: Final = 10
"""With hosted roles opted in, the feature pauses once the spend is within a tenth of the cap."""


@dataclass(frozen=True)
class AutoCandidate:
    """An eligible Offer, as the plan needs it.

    Attributes:
        offer_id: The Offer.
        display_no: Its number, which breaks a tie between equal Scores.
        score: Its current Score.
        generated: Its current text counts as generated (:func:`text_generated`), or a current
            adaptation or rejection exists.
    """

    offer_id: UUID
    display_no: int
    score: int
    generated: bool = False


@dataclass(frozen=True)
class AutoPolicy:
    """What bounds the plan.

    Attributes:
        enabled: Whether the feature is on.
        max_per_run: The jobs this run may still queue: one budget per run.
        hosted_role: The first role the job would call routed to a hosted model, when Bruno
            has not opted in; ``None`` when every role is local or he opted in.
        cap_paused: The cost cap pauses automatic jobs (:func:`cap_paused`).
    """

    enabled: bool = True
    max_per_run: int = DEFAULT_AUTO_MAX_PER_RUN
    hosted_role: str | None = None
    cap_paused: bool = False


@dataclass(frozen=True)
class AutoPlan:
    """Which Offers are queued, best Score first, and each skipped one by its reason.

    Attributes:
        queued: The Offers to queue, in order.
        skipped: The skipped Offers, by reason; every reason is present.
    """

    queued: tuple[UUID, ...] = ()
    skipped: Mapping[AutoSkip, tuple[UUID, ...]] = field(
        default_factory=lambda: MappingProxyType({reason: () for reason in SKIP_REASONS})
    )


class AutoPause(BaseModel):
    """Why the morning list says automatic generation is paused (story 9.4).

    Attributes:
        reason: ``hosted_role`` or ``cost_cap_month``.
        role: The hosted role, with ``hosted_role`` only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: PauseKind
    role: str | None = Field(default=None, min_length=1)


def plan_auto(candidates: Iterable[AutoCandidate], policy: AutoPolicy) -> AutoPlan:
    """Decide which candidates are queued, best Score first, and why each other one is not.

    Precedence: ``disabled`` covers every candidate; then ``already_generated`` per Offer; then
    ``hosted_role`` and ``cost_cap_month`` cover the rest; then the run's budget.
    """
    ranked = sorted(candidates, key=lambda c: (-c.score, c.display_no))
    skipped: dict[AutoSkip, list[UUID]] = {reason: [] for reason in SKIP_REASONS}
    queued: list[UUID] = []
    for candidate in ranked:
        reason = _skip(candidate, policy, len(queued))
        if reason is None:
            queued.append(candidate.offer_id)
        else:
            skipped[reason].append(candidate.offer_id)
    return AutoPlan(
        queued=tuple(queued),
        skipped=MappingProxyType({reason: tuple(ids) for reason, ids in skipped.items()}),
    )


def _skip(candidate: AutoCandidate, policy: AutoPolicy, queued: int) -> AutoSkip | None:
    if not policy.enabled:
        return "disabled"
    if candidate.generated:
        return "already_generated"
    if policy.hosted_role is not None:
        return "hosted_role"
    if policy.cap_paused:
        return "cost_cap_month"
    if queued >= policy.max_per_run:
        return "limit_reached"
    return None


def pause_of(policy: AutoPolicy) -> AutoPause | None:
    """What the morning list says once about a paused feature; ``None`` when not paused."""
    if not policy.enabled:
        return None
    if policy.hosted_role is not None:
        return AutoPause(reason="hosted_role", role=policy.hosted_role)
    if policy.cap_paused:
        return AutoPause(reason="cost_cap_month")
    return None


def refused_by_cap(job: Job) -> bool:
    """Whether the cost cap refused a call of this automatic job (its structured mark)."""
    return job.automatic and job.summary.cost_capped


def cap_paused(*, refused: bool, spent: int | None, cap: int | None, hosted_in_use: bool) -> bool:
    """Whether the cost cap pauses automatic jobs now.

    Args:
        refused: The cap refused an automatic job this UTC month.
        spent: The month-to-date spend, in micro-euros, when known.
        cap: The monthly cap, in micro-euros, when known.
        hosted_in_use: Bruno opted in to hosted roles and the job calls one.

    Returns:
        After a refusal: paused until the cap is raised above the spend (and its margin),
        or for the whole month when the spend is unknown. Without one: paused only when
        hosted roles are in use and the spend is within the margin of the cap.
    """
    if spent is None or cap is None:
        return refused
    near = spent + cap // CAP_MARGIN_PARTS >= cap
    return near if refused else hosted_in_use and near


def job_for_text(job: Job, current: str, first_scored_at: str | None) -> bool:
    """Whether ``job`` was made for the Offer's current text (hashed ``current``).

    A job stored before story 9.4 carries no hash: it matches when it was created at or after
    ``first_scored_at``, when that text was first scored; never without that moment.
    """
    if job.text_hash is not None:
        return job.text_hash == current
    return first_scored_at is not None and job.created_at >= first_scored_at


def infrastructure_failure(job: Job) -> bool:
    """A finished job that gave no CV for a reason other than the gate or the cap."""
    summary = job.summary
    failed = job.result in {"degraded", "failed"}
    return not job.in_flight and failed and not summary.adapt_rejected and not summary.cost_capped


def text_generated(jobs: Iterable[Job]) -> bool:
    """Whether the jobs of one text count as generated: never generate that text again.

    In flight, ended ``ok``, or every attempt rejected by a gate counts; so do
    :data:`MAX_AUTO_ATTEMPTS` infrastructure failures; a cap refusal never counts.
    """
    failures = 0
    for job in jobs:
        if job.in_flight or job.result == "ok" or job.summary.adapt_rejected:
            return True
        failures += infrastructure_failure(job)
    return failures >= MAX_AUTO_ATTEMPTS


def review_tag(  # noqa: PLR0911 - one rule, each exit a named case
    job: Job | None,
    *,
    frozen_since: bool,
    submitted: bool,
    text_current: bool,
    state: AdaptationState,
) -> AutoReview | None:
    """The row's tag from the Offer's latest job; ``None`` without one to show.

    The freeze, the submission and the text are checked first, so every tag, the failed one
    included, clears after a copy or a pre-fill, a submission or a new text.

    Args:
        job: The Offer's latest job, or ``None``.
        frozen_since: A package was frozen (copied or pre-filled) since that job was created.
        submitted: The Application is marked submitted.
        text_current: The job was made for the Offer's current text.
        state: The Offer's outcome under the current key.
    """
    if job is None or not job.automatic or job.in_flight:
        return None
    if submitted or frozen_since or not text_current:
        return None
    if state == "rejected":
        return "no_version_kept"
    if state == "adapted_stale":
        return None
    if state == "adapted":
        summary = job.summary
        if summary.tone_flags or summary.keyword_flags or summary.answers_result == "failed":
            return "ready_to_check"
        if summary.answers_result == "degraded" or summary.answers_unchecked:
            return "ready_unchecked_answers"
        return "ready_to_review"
    return "generation_failed" if job.result in {"degraded", "failed"} else None
