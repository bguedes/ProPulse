"""The two stages a generation job runs, as the job sees them (stories 3.7, 3.8, 9.2, 9.4).

Split out of :mod:`propulse.pipeline.generation`, which re-exports every name: each stage's run
becomes a :class:`StageOutcome`, its result without its artifact and its counts for the result
line, including whether the cost cap refused a call and whether the gate rejected every attempt
(story 9.4), as structured marks on the job's summary.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from pydantic import BaseModel

from propulse.domain.adaptation import Adaptation
from propulse.domain.answers import AnswerDraft
from propulse.domain.jobs import JobSummary, StageName, clip
from propulse.domain.offers import Offer
from propulse.pipeline.results import StageResult

type Progress = Callable[[str], None]

STAGE_LABELS: Final[Mapping[StageName, tuple[str, str, str]]] = {
    "adapt": ("Adapting CV for Offer #{n}", "CV adapted for Offer #{n}", "CV adaptation"),
    "answers": (
        "Drafting answers for Offer #{n}",
        "Answers drafted for Offer #{n}",
        "Answer drafting",
    ),
}
"""Per stage: the line of its start, the line of its ``ok`` end, and its name otherwise."""
STORED_SUFFIX: Final = " (stored result)"
NO_QUESTION_LINE: Final = "No open question to answer for Offer #{n}"
NO_REASON: Final = "check the app's output"


@dataclass(frozen=True)
class StageOutcome:
    """What one stage run produced, for the job.

    Attributes:
        result: The stage's result; its artifact is not kept in the job.
        summary: Its counts, for the result line.
        done_line: The terminal line of an ``ok`` end, when the stage's usual one does not
            fit (no open question to answer); ``None`` for the usual one.
    """

    result: StageResult[BaseModel]
    summary: JobSummary
    done_line: str | None = None


type StageRun = Callable[[Offer, bool, Progress], StageOutcome]
"""Runs one stage on an Offer, forced or not, reporting progress lines; may raise."""
type AdaptRun = Callable[..., StageResult[Adaptation]]
type AnswersRun = Callable[..., StageResult[AnswerDraft]]


def plain_result[T: BaseModel](result: StageResult[T]) -> StageResult[BaseModel]:
    """``result`` without its artifact, which the job does not keep."""
    return StageResult[BaseModel](
        status=result.status,
        reason=result.reason,
        run_key=result.run_key,
        duration_ms=result.duration_ms,
        cache_hit=result.cache_hit,
        cost_capped=result.cost_capped,
        rejected=result.rejected,
    )


def adapt_stage(adapt: AdaptRun) -> StageRun:
    """The ``adapt`` stage over ``AdaptStage.run(offer, force=, on_progress=)``."""

    def run(offer: Offer, force: bool, progress: Progress) -> StageOutcome:
        result = adapt(offer, force=force, on_progress=progress)
        artifact = result.artifact
        summary = JobSummary(
            cache_hit=result.cache_hit,
            tone_flags=0 if artifact is None else len(artifact.tone_violations),
            keyword_flags=0 if artifact is None else len(artifact.missing_keywords),
        )
        return StageOutcome(plain_result(result), summary)

    return run


def answers_stage(draft: AnswersRun) -> StageRun:
    """The ``answers`` stage over ``AnswersStage.run(offer, force=, on_progress=)``."""

    def run(offer: Offer, force: bool, progress: Progress) -> StageOutcome:
        result = draft(offer, force=force, on_progress=progress)
        artifact = result.artifact
        summary = JobSummary() if artifact is None else _answers_summary(artifact, result)
        none_asked = result.status == "ok" and artifact is None
        line = NO_QUESTION_LINE.format(n=offer.display_no) if none_asked else None
        return StageOutcome(plain_result(result), summary, line)

    return run


def _answers_summary(draft: AnswerDraft, result: StageResult[AnswerDraft]) -> JobSummary:
    """The answers' counts: how many, flagged, unchecked, and drafted or kept by this job."""
    new = () if result.cache_hit else tuple(a for a in draft.answers if draft.drafted_here(a))
    return JobSummary(
        answers=len(draft.answers),
        answer_flags=draft.flagged_count,
        answers_unchecked=sum(answer.claim_check is None for answer in draft.answers),
        answers_drafted=len(new),
        answers_kept=len(draft.answers) - len(new),
        answer_flags_new=sum(answer.flagged for answer in new),
    )


def with_result(stage: StageName, outcome: StageOutcome) -> JobSummary:
    """The stage's counts, how it ended when it is the answers stage, and its cap and gate marks."""
    result = outcome.result
    marks: dict[str, object] = {}
    if result.cost_capped:
        marks["cost_capped"] = True
    if result.rejected and stage == "adapt":
        marks["adapt_rejected"] = True
    if stage == "answers":
        marks |= {"answers_result": result.status, "answers_reason": result.reason}
    return outcome.summary.model_copy(update=marks) if marks else outcome.summary


def terminal_line(stage: StageName, display_no: int, result: StageResult[BaseModel]) -> str:
    """The terminal event's line: ``CV adapted for Offer #12``, or the name, status and reason."""
    _, done, name = STAGE_LABELS[stage]
    if result.status == "ok":
        return done.format(n=display_no) + (STORED_SUFFIX if result.cache_hit else "")
    return clip(f"{name} {result.status}: {result.reason or NO_REASON}")
