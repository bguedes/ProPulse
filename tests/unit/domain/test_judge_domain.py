"""Story 4.3: the Judge's scorelines and decision, header regularity, and the stored record."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.cv import (
    CredentialEntry,
    CvDocument,
    CvHeader,
    ExperienceEntry,
    LanguageEntry,
)
from propulse.domain.ensemble import (
    MAX_REASON_LENGTH,
    CvCandidate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    GatedCandidate,
    JudgeDecision,
    JudgeScoreline,
    RunStatus,
    decision_problem,
    ensemble_run_key_of,
    judge_run_key,
    section_header_regularity,
)
from propulse.domain.ensemble_record import (
    MAX_RUN_REASON_LENGTH,
    CandidateOutcome,
    CandidateRecord,
    NewEnsembleRecord,
    dominating,
    kept_rows,
    record_of,
)
from propulse.domain.run_keys import stage_run_key
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.ensemble import RATIONALE, decision_for, scoreline

ATS, RECRUITER, BALANCED = EnsembleAdapter
OFFER = UUID(int=7)


def _entry(period: str, employer: str = "Acme", role: str = "Architect") -> ExperienceEntry:
    return ExperienceEntry(employer=employer, role=role, period_text=period, bullets=("Built.",))


def _cv(**changes: object) -> CvDocument:
    base = CvDocument(
        header=CvHeader(name="Bruno Guedes"),
        summary=("Architect of data platforms.",),
        experience=(_entry("03/2021 - today"), _entry("2017 - 2021"), _entry("2012 - 2017")),
        education=(CredentialEntry(title="MSc"),),
        languages=(LanguageEntry(name="English"),),
    )
    return base.model_copy(update=changes)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, 100),
        ({"summary": ()}, 86),
        ({"education": (), "languages": ()}, 71),
        ({"experience": (_entry("2012 - 2017"), _entry("03/2021 - today"))}, 86),
        ({"experience": (_entry("2021 - today"), _entry(""))}, 71),  # one dated, one undated
        ({"experience": (_entry("2021", role=" "),)}, 71),  # one entry shows no order
        ({"experience": (_entry("2021 - today"),)}, 86),  # complete, but no order to show
        ({"experience": (_entry("2021 - today"), _entry("2015 - 2021"))}, 100),
        ({"header": CvHeader(name=" "), "summary": ()}, 71),
        ({"experience": ()}, 57),  # empty: the order and the fields fail too, never free
    ],
)
def test_header_regularity_scores_presence_order_and_completeness(
    changes: dict[str, object], expected: int
) -> None:
    cv = _cv(**changes)

    assert section_header_regularity(cv) == expected
    assert section_header_regularity(cv) == section_header_regularity(cv)  # the same every time


def test_header_regularity_ignores_certifications() -> None:
    with_one = _cv(certifications=(CredentialEntry(title="OCI Architect"),))

    assert section_header_regularity(with_one) == section_header_regularity(_cv()) == 100


@pytest.mark.parametrize("bad", [-1, 101, 140])
def test_a_score_out_of_range_is_refused(bad: int) -> None:
    with pytest.raises(ValidationError):
        JudgeScoreline(
            adapter=ATS, keyword_recall=bad, narrative_coherence=50, tone_alignment=50, verdict="v"
        )


@pytest.mark.parametrize(
    "verdict",
    ["", "   ", "two\nlines", "two\rlines", "two\u2028lines", "two\x85lines", "x" * 161],
)
def test_a_verdict_is_one_short_line(verdict: str) -> None:
    with pytest.raises(ValidationError):
        JudgeScoreline(
            adapter=ATS, keyword_recall=1, narrative_coherence=1, tone_alignment=1, verdict=verdict
        )


def test_a_rationale_is_one_line_and_a_decision_scores_someone() -> None:
    with pytest.raises(ValidationError):
        JudgeDecision(scorelines=(scoreline(ATS),), winner=ATS, rationale="a\nb")
    with pytest.raises(ValidationError):
        JudgeDecision(scorelines=(), winner=ATS, rationale="r")
    with pytest.raises(ValidationError):
        JudgeDecision.model_validate(
            {"scorelines": [scoreline(ATS).model_dump()], "winner": "judge", "rationale": "r"}
        )


def test_the_judge_never_returns_factual_preservation() -> None:
    assert "factual_preservation" not in JudgeScoreline.model_fields
    assert "section_header_regularity" not in JudgeScoreline.model_fields
    with pytest.raises(ValidationError):
        JudgeScoreline.model_validate({**scoreline(ATS).model_dump(), "factual_preservation": 90})


def test_a_decision_stands_only_for_exactly_its_survivors() -> None:
    both = [ATS, RECRUITER]

    assert decision_problem(decision_for(both), both) is None
    assert decision_problem(decision_for(both, BALANCED), both) == (
        "the Judge named balanced, not a survivor"
    )
    assert decision_problem(decision_for([ATS]), both) == (
        "the Judge scored ats, not each survivor once"
    )
    twice = JudgeDecision(
        scorelines=(scoreline(ATS), scoreline(ATS)), winner=ATS, rationale=RATIONALE
    )
    assert decision_problem(twice, [ATS]) == "the Judge scored ats, ats, not each survivor once"
    assert decision_for(both).scoreline(BALANCED) is None


def _survivor(adapter: EnsembleAdapter) -> GatedCandidate:
    return GatedCandidate(adapter=adapter, role=adapter.role, cv=adapted_document(), duration_ms=1)


def _run(*survivors: EnsembleAdapter, **judge: object) -> EnsembleRun:
    dropped = [a for a in EnsembleAdapter if a not in survivors]
    return EnsembleRun(
        candidates=tuple(
            CvCandidate(adapter=a, role=a.role, cv=adapted_document(), duration_ms=1)
            for a in survivors
        ),
        dropped=tuple(DroppedNode(adapter=a, reason="timeout") for a in dropped),
        survivors=tuple(_survivor(a) for a in survivors),
        **judge,  # type: ignore[arg-type]
    )


def test_a_judged_run_has_its_winner_and_its_status_by_survivors() -> None:
    three = _run(*EnsembleAdapter, decision=decision_for(list(EnsembleAdapter)))
    one = _run(BALANCED, decision=decision_for([BALANCED]))

    assert (three.status, three.winner, three.reason) == (RunStatus.OK, RECRUITER, None)
    assert (one.status, one.winner) == (RunStatus.DEGRADED, BALANCED)
    assert one.reason == "ats dropped: timeout; recruiter dropped: timeout"


def test_a_failed_judge_is_judge_unavailable_with_its_reason_first() -> None:
    two = _run(ATS, RECRUITER, judge_failure="timeout")
    one = _run(ATS, judge_failure="LlmSchemaViolation")

    assert (two.status, two.winner) == (RunStatus.JUDGE_UNAVAILABLE, None)
    assert two.reason == "judge unavailable: timeout"
    assert one.status is RunStatus.JUDGE_UNAVAILABLE
    assert one.reason == (
        "judge unavailable: LlmSchemaViolation; recruiter dropped: timeout; "
        "balanced dropped: timeout"
    )
    assert _run(ATS, judge_failure="x" * 300).judge_failure == "x" * MAX_REASON_LENGTH


def test_a_run_refuses_an_impossible_judgement() -> None:
    with pytest.raises(ValidationError, match="never both"):
        _run(ATS, decision=decision_for([ATS]), judge_failure="timeout")
    with pytest.raises(ValidationError, match="only with a survivor"):
        _run(judge_failure="timeout")
    with pytest.raises(ValidationError, match="not a survivor"):
        _run(ATS, decision=decision_for([ATS, RECRUITER], RECRUITER))


def test_no_survivor_wins_over_a_judge_status() -> None:
    assert _run().status is RunStatus.NO_SURVIVOR


def test_the_judge_and_run_keys_are_stage_keys() -> None:
    assert judge_run_key(OFFER, "a" * 16, "b" * 16) == stage_run_key(
        "ensemble:judge", OFFER, "a" * 16, "b" * 16
    )
    assert ensemble_run_key_of(OFFER, "a" * 16, "b" * 16) == stage_run_key(
        "ensemble", OFFER, "a" * 16, "b" * 16
    )


def test_the_record_computes_each_score_once_and_enforces_facts() -> None:
    run = _run(ATS, RECRUITER, decision=decision_for([ATS, RECRUITER]), judge_duration_ms=40)

    record = record_of(run, offer_id=OFFER, run_key="a" * 16, config_version="b" * 16)

    assert (record.status, record.winner, record.rationale) == (RunStatus.OK, RECRUITER, RATIONALE)
    assert record.judge_duration_ms == 40
    [ats, recruiter, balanced] = record.candidates
    assert (ats.keyword_recall, ats.narrative_coherence, ats.tone_alignment) == (70, 80, 75)
    assert ats.section_header_regularity == section_header_regularity(adapted_document())
    assert ats.factual_preservation == "enforced" and ats.judged
    assert recruiter.verdict == scoreline(RECRUITER).verdict
    assert balanced.outcome is CandidateOutcome.DROPPED and balanced.drop_reason == "timeout"
    assert balanced.factual_preservation is None and not balanced.judged


def test_a_record_row_fits_its_outcome() -> None:
    cv = adapted_document()
    with pytest.raises(ValidationError, match="only a kept candidate carries a CV"):
        CandidateRecord(adapter=ATS, outcome=CandidateOutcome.DROPPED, cv=cv, drop_reason="x")
    with pytest.raises(ValidationError, match="regularity"):
        CandidateRecord(
            adapter=ATS, outcome=CandidateOutcome.KEPT, cv=cv, factual_preservation="enforced"
        )
    with pytest.raises(ValidationError, match="all three Judge scores"):
        CandidateRecord(
            adapter=ATS,
            outcome=CandidateOutcome.KEPT,
            cv=cv,
            factual_preservation="enforced",
            section_header_regularity=100,
            keyword_recall=50,
        )
    with pytest.raises(ValidationError, match="gate failures"):
        CandidateRecord(adapter=ATS, outcome=CandidateOutcome.DISCARDED)
    with pytest.raises(ValidationError, match="drop reason"):
        CandidateRecord(adapter=ATS, outcome=CandidateOutcome.DROPPED)


def test_a_record_names_a_kept_winner_with_its_rationale() -> None:
    dropped = CandidateRecord(adapter=ATS, outcome=CandidateOutcome.DROPPED, drop_reason="x")
    common = {"offer_id": OFFER, "run_key": "k", "config_version": "c"}

    with pytest.raises(ValidationError, match="kept candidate"):
        NewEnsembleRecord(
            **common, status=RunStatus.OK, winner=ATS, rationale="r", candidates=(dropped,)
        )
    with pytest.raises(ValidationError, match="rationale"):
        NewEnsembleRecord(**common, status=RunStatus.NO_SURVIVOR, rationale="r")
    with pytest.raises(ValidationError, match="more than once"):
        NewEnsembleRecord(**common, status=RunStatus.NO_SURVIVOR, candidates=(dropped, dropped))
    record = NewEnsembleRecord(
        **common, status=RunStatus.NO_SURVIVOR, reason="ats dropped: x", candidates=(dropped,)
    )
    assert record.candidate(ATS) == dropped and record.candidate(RECRUITER) is None


def _kept_row(adapter: EnsembleAdapter) -> CandidateRecord:
    return CandidateRecord(
        adapter=adapter,
        outcome=CandidateOutcome.KEPT,
        cv=adapted_document(),
        section_header_regularity=100,
        factual_preservation="enforced",
    )


COMMON = {"offer_id": OFFER, "run_key": "k", "config_version": "c"}
WON = {"winner": ATS, "rationale": "r"}


@pytest.mark.parametrize(
    ("status", "kept", "fields"),
    [
        (RunStatus.OK, (ATS,), {**WON}),  # ok needs two kept
        (RunStatus.OK, (ATS, RECRUITER), {}),  # and a winner
        (RunStatus.DEGRADED, (ATS, RECRUITER), {**WON, "reason": "x"}),  # exactly one kept
        (RunStatus.DEGRADED, (ATS,), {"reason": "x"}),  # which wins
        (RunStatus.NO_SURVIVOR, (ATS,), {"reason": "x"}),  # no kept row
        (RunStatus.JUDGE_UNAVAILABLE, (ATS,), {**WON, "reason": "x", "judge_failure": "t"}),
        (RunStatus.JUDGE_UNAVAILABLE, (), {"reason": "x", "judge_failure": "t"}),
        (RunStatus.OK, (ATS, RECRUITER), {**WON, "reason": "x"}),  # ok has no reason
        (RunStatus.DEGRADED, (ATS,), {**WON}),  # anything else has one
        (RunStatus.JUDGE_UNAVAILABLE, (ATS,), {"reason": "x"}),  # its failure is named
        (RunStatus.OK, (ATS, RECRUITER), {**WON, "judge_failure": "t"}),
        (RunStatus.DEGRADED, (ATS,), {**WON, "reason": "x" * 601}),  # the reason is capped
        (RunStatus.OK, (ATS, RECRUITER), {**WON, "judge_order": (ATS,)}),  # shown the kept
    ],
)
def test_a_record_status_agrees_with_its_rows(
    status: RunStatus, kept: tuple[EnsembleAdapter, ...], fields: dict[str, object]
) -> None:
    rows = tuple(_kept_row(adapter) for adapter in kept)

    with pytest.raises(ValidationError):
        NewEnsembleRecord.model_validate({**COMMON, "status": status, "candidates": rows, **fields})


@pytest.mark.parametrize(
    ("status", "kept", "fields"),
    [
        (RunStatus.OK, (ATS, RECRUITER), {**WON, "judge_order": (RECRUITER, ATS)}),
        (RunStatus.DEGRADED, (ATS,), {**WON, "reason": "x"}),
        (RunStatus.NO_SURVIVOR, (), {"reason": "x"}),
        (RunStatus.JUDGE_UNAVAILABLE, (ATS,), {"reason": "x", "judge_failure": "t"}),
    ],
)
def test_a_consistent_record_is_accepted(
    status: RunStatus, kept: tuple[EnsembleAdapter, ...], fields: dict[str, object]
) -> None:
    rows = tuple(_kept_row(adapter) for adapter in kept)

    record = NewEnsembleRecord.model_validate(
        {**COMMON, "status": status, "candidates": rows, **fields}
    )

    assert record.status is status


def test_a_long_reason_is_cut_to_the_cap_when_recorded() -> None:
    run = _run(ATS, judge_failure="x" * MAX_REASON_LENGTH)

    record = record_of(run, offer_id=OFFER, run_key="a" * 16, config_version="b" * 16)

    assert record.reason is not None and len(record.reason) <= MAX_RUN_REASON_LENGTH
    assert record.judge_failure == "x" * MAX_REASON_LENGTH


def test_a_dominated_winner_is_named() -> None:
    def judged(adapter: EnsembleAdapter, score: int) -> CandidateRecord:
        return _kept_row(adapter).model_copy(
            update={
                "keyword_recall": score,
                "narrative_coherence": score,
                "tone_alignment": score,
                "verdict": "v",
            }
        )

    rows = (judged(ATS, 90), judged(RECRUITER, 10), judged(BALANCED, 10))
    record = NewEnsembleRecord.model_validate(
        {
            **COMMON,
            "status": RunStatus.OK,
            "candidates": rows,
            "winner": RECRUITER,
            "rationale": "r",
        }
    )

    assert dominating(record) == (ATS,)  # balanced ties, so it does not dominate
    assert dominating(record.model_copy(update={"winner": ATS})) == ()
    assert kept_rows(record) == rows
