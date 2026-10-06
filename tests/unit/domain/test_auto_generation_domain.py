"""Story 9.4's pure rules: the plan, the cost pause, a text's jobs, and the row's tag."""

import pytest

from propulse.domain.auto_generation import (
    SKIP_REASONS,
    AdaptationState,
    AutoCandidate,
    AutoPause,
    AutoPolicy,
    cap_paused,
    job_for_text,
    pause_of,
    plan_auto,
    refused_by_cap,
    review_tag,
    text_generated,
)
from propulse.domain.ids import uuid7
from propulse.domain.jobs import Job, JobResult, JobStatus, JobSummary

CREATED = "2026-10-05T04:00:00.000Z"
CAP = 10_000_000


def _candidate(score: int, display_no: int, *, generated: bool = False) -> AutoCandidate:
    return AutoCandidate(uuid7(), display_no, score, generated)


def _job(
    result: JobResult | None = "ok",
    *,
    auto: bool = True,
    joined: bool = False,
    text_hash: str | None = "a" * 16,
    created_at: str = CREATED,
    **summary: object,
) -> Job:
    return Job.model_validate(
        {
            "id": uuid7(),
            "offer_id": uuid7(),
            "display_no": 4,
            "actor": "system" if auto else "bruno",
            "trigger": "auto" if auto else "manual",
            "text_hash": text_hash,
            "joined_at": CREATED if joined else None,
            "status": JobStatus.QUEUED if result is None else JobStatus.FINISHED,
            "result": result,
            "summary": JobSummary.model_validate(summary),
            "created_at": created_at,
        }
    )


# ------------------------------------------------------------------------------ the plan
def test_the_plan_queues_the_best_score_first_up_to_the_budget() -> None:
    low, high, tie_late, tie_early = (
        _candidate(72, 1),
        _candidate(95, 2),
        _candidate(80, 9),
        _candidate(80, 3),
    )

    plan = plan_auto([low, high, tie_late, tie_early], AutoPolicy(max_per_run=3))

    assert plan.queued == (high.offer_id, tie_early.offer_id, tie_late.offer_id)
    assert plan.skipped["limit_reached"] == (low.offer_id,)


def test_a_generated_offer_does_not_count_toward_the_budget() -> None:
    done, fresh = _candidate(99, 1, generated=True), _candidate(75, 2)

    plan = plan_auto([done, fresh], AutoPolicy(max_per_run=1))

    assert plan.queued == (fresh.offer_id,)
    assert plan.skipped["already_generated"] == (done.offer_id,)


@pytest.mark.parametrize(
    ("policy", "reason"),
    [
        (AutoPolicy(enabled=False), "disabled"),
        (AutoPolicy(hosted_role="CV_ADAPTER"), "hosted_role"),
        (AutoPolicy(cap_paused=True), "cost_cap_month"),
        (AutoPolicy(max_per_run=0), "limit_reached"),
    ],
)
def test_a_pause_queues_nothing_and_names_its_reason(policy: AutoPolicy, reason: str) -> None:
    candidates = [_candidate(90, 1), _candidate(80, 2)]

    plan = plan_auto(candidates, policy)

    assert plan.queued == ()
    assert set(plan.skipped[reason]) == {c.offer_id for c in candidates}  # type: ignore[index]
    assert set(plan.skipped) == set(SKIP_REASONS)


def test_the_pause_is_said_once_with_its_role_or_the_cap() -> None:
    assert pause_of(AutoPolicy()) is None
    assert pause_of(AutoPolicy(enabled=False, hosted_role="CV_ADAPTER")) is None
    assert pause_of(AutoPolicy(hosted_role="ANSWER_DRAFTER")) == AutoPause(
        reason="hosted_role", role="ANSWER_DRAFTER"
    )
    assert pause_of(AutoPolicy(cap_paused=True)) == AutoPause(reason="cost_cap_month")


# ------------------------------------------------------------------------------ the cost pause
def test_a_cap_refusal_is_the_structured_mark_of_an_automatic_job() -> None:
    assert refused_by_cap(_job("degraded", cost_capped=True))
    assert refused_by_cap(_job("ok", cost_capped=True))  # an answer or a retry refused
    assert not refused_by_cap(_job("degraded", answers_reason="the cost cap"))  # never a substring
    assert not refused_by_cap(_job("degraded", auto=False, cost_capped=True))
    assert not refused_by_cap(_job("degraded", joined=True, cost_capped=True))  # now the user's


def test_after_a_refusal_the_pause_lasts_until_the_cap_is_raised_above_the_spend() -> None:
    assert cap_paused(refused=True, spent=None, cap=None, hosted_in_use=False)
    assert cap_paused(refused=True, spent=CAP - 1, cap=CAP, hosted_in_use=False)
    assert not cap_paused(refused=True, spent=CAP - 1, cap=2 * CAP, hosted_in_use=False)


def test_without_a_refusal_only_hosted_use_near_the_cap_pauses() -> None:
    near = CAP - CAP // 20
    assert cap_paused(refused=False, spent=near, cap=CAP, hosted_in_use=True)
    assert not cap_paused(refused=False, spent=near, cap=CAP, hosted_in_use=False)
    assert not cap_paused(refused=False, spent=CAP // 2, cap=CAP, hosted_in_use=True)
    assert not cap_paused(refused=False, spent=None, cap=None, hosted_in_use=True)


# ------------------------------------------------------------------------------ a text's jobs
def test_a_job_matches_its_text_by_hash_or_when_older_after_the_text_was_scored() -> None:
    assert job_for_text(_job(), "a" * 16, None)
    assert not job_for_text(_job(), "b" * 16, None)
    legacy = _job(text_hash=None, created_at="2026-09-10T00:00:00.000Z")
    assert job_for_text(legacy, "b" * 16, "2026-09-01T00:00:00.000Z")
    assert not job_for_text(legacy, "b" * 16, "2026-09-20T00:00:00.000Z")
    assert not job_for_text(legacy, "b" * 16, None)


def test_a_text_counts_as_generated_unless_its_jobs_failed_for_the_infrastructure() -> None:
    assert text_generated([_job("ok")])
    assert text_generated([_job(None)])  # in flight
    assert text_generated([_job("failed", adapt_rejected=True)])  # no version kept
    assert not text_generated([_job("failed")])
    assert text_generated([_job("failed"), _job("degraded")])  # the second infrastructure failure
    assert not text_generated([_job("degraded", cost_capped=True)] * 3)  # the cap never counts
    assert not text_generated([])


# ------------------------------------------------------------------------------ the tag
def _tag(job: Job | None, state: AdaptationState = "adapted", **facts: bool) -> str | None:
    found = {"frozen_since": False, "submitted": False, "text_current": True, **facts}
    return review_tag(job, state=state, **found)


def test_ready_while_the_drafts_are_current_and_nothing_was_frozen() -> None:
    job = _job("ok", answers_result="ok")

    assert _tag(job) == "ready_to_review"
    assert _tag(job, frozen_since=True) is None  # copied or pre-filled
    assert _tag(job, submitted=True) is None
    assert _tag(job, text_current=False) is None
    assert _tag(job, "adapted_stale") is None


def test_ready_carries_what_to_check() -> None:
    assert _tag(_job("ok", answers_result="ok", tone_flags=1)) == "ready_to_check"
    assert _tag(_job("ok", answers_result="failed")) == "ready_to_check"
    assert _tag(_job("ok", answers_result="degraded")) == "ready_unchecked_answers"
    assert _tag(_job("ok", answers_result="ok", answers_unchecked=2)) == "ready_unchecked_answers"


def test_failed_only_without_a_usable_adaptation_and_cleared_like_the_others() -> None:
    failed = _job("failed")

    assert _tag(failed, "none") == "generation_failed"
    assert _tag(failed, "adapted") == "ready_to_review"  # a usable CV exists
    assert _tag(failed, "rejected") == "no_version_kept"
    assert _tag(failed, "none", frozen_since=True) is None
    assert _tag(failed, "none", submitted=True) is None
    assert _tag(failed, "none", text_current=False) is None


def test_no_tag_for_the_user_s_jobs_joined_ones_or_jobs_in_flight() -> None:
    for job in (_job("ok", auto=False), _job("ok", joined=True), _job(None), None):
        assert _tag(job) is None
