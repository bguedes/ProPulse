"""Story 9.5's pure rules: which pre-fill button shows, and when a fill must wait for drafts."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from propulse.domain.answers import (
    AnswerDraft,
    AnswerField,
    AnswerView,
    DraftedAnswer,
    needs_drafting,
)
from propulse.domain.jobs import Job, JobStatus
from propulse.domain.prefill import PREFILL_BOUND_SECONDS
from propulse.domain.prefill_press import (
    NO_DRAFTING,
    PRESS_BOUND_SECONDS,
    PRESS_MARGIN_SECONDS,
    READ_ADVICE_DAYS,
    READ_BOUND_SECONDS,
    DraftingRecord,
    DraftingState,
    PrefillReview,
    PrefillStep,
    drafting_state,
    read_is_fresh,
)

NOW = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
READ = "2026-10-06T08:00:00.000Z"
STOPPED = "2026-10-06T08:01:00.000Z"
DRAFTED = "2026-10-06T08:02:00.000Z"
LATER = "2026-10-06T08:30:00.000Z"
JOB = UUID(int=7)
QUESTION = AnswerField(label="Why this team?", char_budget=500)
RECORD = DraftingRecord(job_id=JOB, observed_at=READ, at=STOPPED)


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _job(*, result: str = "ok", status: JobStatus = JobStatus.FINISHED, job_id: UUID = JOB) -> Job:
    return Job(
        id=job_id,
        offer_id=UUID(int=1),
        display_no=1,
        scope="answers",
        status=status,
        result=result if status is JobStatus.FINISHED else None,  # type: ignore[arg-type]
        created_at=STOPPED,
        finished_at=DRAFTED if status is JobStatus.FINISHED else None,
    )


def _draft(*labels: str, at: str = DRAFTED, drafted: tuple[str, ...] | None = None) -> AnswerDraft:
    return AnswerDraft(
        run_key="a" * 16,
        cache_key="a" * 16,
        offer_id=UUID(int=1),
        target_language="en",
        prompt_version="p",
        answers=tuple(
            DraftedAnswer(field=label, text="An answer.", char_budget=500) for label in labels
        ),
        drafted=drafted,
        created_at=at,
    )


def _state(**changes: object) -> DraftingState:
    arguments: dict[str, object] = {
        "read_at": READ,
        "record": RECORD,
        "filled_at": None,
        "job": _job(),
        "draft": _draft("Why this team?", "New?", drafted=("New?",)),
        "complete": lambda: True,
        "now": NOW,
    }
    return drafting_state(**(arguments | changes))  # type: ignore[arg-type]


def test_the_press_own_job_ended_ok_makes_it_fill_with_its_drafted_labels() -> None:
    state = _state()

    assert state.step is PrefillStep.FILL and not state.failed
    assert state.review == PrefillReview(drafted=("New?",))  # only that job's drafted fields


@pytest.mark.parametrize(
    "changes",
    [
        {"record": None},  # no press stopped for drafting
        {"read_at": LATER},  # a newer read (Relire): the record is of another read
        {"read_at": None},
        {"filled_at": LATER},  # a fill used that read
        {"job": _job(status=JobStatus.RUNNING)},  # still drafting
        {"job": _job(job_id=UUID(int=8))},  # another job ran since (a regeneration)
        {"job": None},
    ],
)
def test_anything_else_keeps_read_then_fill(changes: dict[str, object]) -> None:
    assert _state(**changes) == NO_DRAFTING


def test_a_failed_or_incomplete_drafting_is_named() -> None:
    assert _state(job=_job(result="failed")).failed is True
    assert _state(draft=_draft("Why this team?", at=READ)).failed is True  # not its draft
    degraded = _job(result="degraded")
    assert _state(job=degraded, complete=lambda: False) == DraftingState(failed=True)
    assert _state(job=degraded, complete=lambda: True).step is PrefillStep.FILL


def test_a_read_older_than_the_advice_is_read_again() -> None:
    read = NOW - timedelta(days=READ_ADVICE_DAYS, minutes=1)
    fresh = NOW - timedelta(days=READ_ADVICE_DAYS - 1)
    old = DraftingRecord(job_id=JOB, observed_at=_iso(read), at=STOPPED)

    assert read_is_fresh(_iso(fresh), NOW) is True
    assert read_is_fresh(_iso(read), NOW) is False
    assert _state(read_at=_iso(read), record=old) == NO_DRAFTING
    assert READ_ADVICE_DAYS == 30  # the field panel's own "relire conseillé" (formRead.ts)


def test_an_unparsable_time_raises_for_the_caller_to_fall_back() -> None:
    with pytest.raises(ValueError):
        _state(record=RECORD.model_copy(update={"at": "not a time"}))


def test_the_press_bound_is_the_read_the_fill_and_a_margin() -> None:
    assert PRESS_MARGIN_SECONDS == 20.0
    assert PRESS_BOUND_SECONDS == READ_BOUND_SECONDS + PREFILL_BOUND_SECONDS + 20.0


def _view(*, draft: str | None, edited: bool = False, stale: bool = False) -> AnswerView:
    return AnswerView(
        field=QUESTION.label,
        char_budget=500,
        draft=draft,
        edited=edited,
        text="Mine." if edited else (draft or ""),
        stale=stale,
    )


def test_a_fill_waits_for_a_question_without_a_current_draft() -> None:
    def key() -> str:
        return "a" * 16

    draft = _draft(QUESTION.label)
    assert needs_drafting(None, None, (QUESTION,), key) is True  # nothing drafted yet
    assert needs_drafting([_view(draft=None)], draft, (QUESTION,), key) is True
    assert needs_drafting([_view(draft="x", stale=True)], draft, (QUESTION,), key) is True
    assert needs_drafting([_view(draft="x")], draft, (QUESTION,), lambda: "b" * 16) is True
    assert needs_drafting([_view(draft="x")], draft, (QUESTION,), key) is False
    assert needs_drafting([_view(draft=None, edited=True)], None, (QUESTION,), key) is False
    assert needs_drafting((), None, (), key) is False  # no open question
