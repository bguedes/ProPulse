"""Story 4.3: the Judge scores the survivors, picks the winner, and the run is stored."""

import time
from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    NODE_TIMEOUT_MARGIN_S,
    TIMEOUT_REASON,
    EnsembleAdapter,
    JudgeDecision,
    RunStatus,
    ensemble_run_key_of,
    judge_order,
    judge_run_key,
    section_header_regularity,
)
from propulse.domain.ensemble_record import (
    CandidateOutcome,
    EnsembleRecord,
    NewEnsembleRecord,
)
from propulse.domain.ids import uuid7
from propulse.domain.llm import LlmRole
from propulse.ensemble import Ensemble
from propulse.ensemble.events import (
    COMPLETED_EVENT,
    FAILED_EVENT,
    JUDGE_DOMINATED_EVENT,
    JUDGE_SCORED_EVENT,
    JUDGE_UNAVAILABLE_EVENT,
)
from propulse.ensemble.graph import NO_DECISION_REASON, RunScope, _judgement
from propulse.ensemble.prompt_files import load_judge_prompt
from propulse.ports.errors import CostCapExceeded, LlmUnavailable, StoreError
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.ensemble import (
    CHAINS,
    RATIONALE,
    ScriptedJudge,
    ScriptedSource,
    banned_document,
    budgets,
    decision_for,
    invented_document,
    scoreline,
)
from tests.fixtures.scoring import offer

ATS, RECRUITER, BALANCED = EnsembleAdapter
SHORT_TIMEOUT_S = 0.3
SLOW_CALL_S = 0.8


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class MemoryRuns:
    """An in-memory :class:`EnsembleRunRepository`; ``fail`` makes ``add`` raise."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.records: list[EnsembleRecord] = []

    def add(self, record: NewEnsembleRecord) -> EnsembleRecord:
        if self.fail:
            raise StoreError("the store failed to record the Ensemble run")
        stored = EnsembleRecord.model_validate(
            {**record.model_dump(), "id": uuid7(), "created_at": "2026-10-03T07:00:00.000Z"}
        )
        self.records.append(stored)
        return stored

    def latest_for_offer(self, offer_id: UUID) -> EnsembleRecord | None:
        found = [item for item in self.records if item.offer_id == offer_id]
        return found[-1] if found else None


def _ensemble(
    source: ScriptedSource | None = None,
    judge: ScriptedJudge | None = None,
    runs: MemoryRuns | None = None,
    *,
    judge_budget: float = 5.0,
    margin: float = 0.0,
) -> Ensemble:
    return Ensemble(
        source or ScriptedSource(),
        gateway=judge or ScriptedJudge(),
        budgets=budgets(judge=judge_budget),
        chain_versions=CHAINS,
        runs=runs,
        node_margin_s=margin,
    )


def test_three_survivors_are_scored_and_recruiter_wins(sink: RecordingSink) -> None:
    judge, runs = ScriptedJudge(), MemoryRuns()
    target = offer(1)
    ensemble = _ensemble(judge=judge, runs=runs)

    stored = ensemble.record(target)

    assert (stored.status, stored.winner, stored.rationale) == (RunStatus.OK, RECRUITER, RATIONALE)
    [call] = judge.calls
    digest = ScriptedSource().inputs_of(target).input_hash()
    key = judge_run_key(target.id, digest, ensemble.config_version)
    assert call.adapters == judge_order((ATS, RECRUITER, BALANCED), key)  # rotated by its key
    assert stored.judge_order == call.adapters  # the order shown is stored
    assert call.timeout_s == 5.0  # the JUDGE call budget
    assert call.run_key == key
    assert stored.run_key == ensemble_run_key_of(target.id, digest, ensemble.config_version)
    assert stored.config_version == ensemble.config_version
    kept = [row for row in stored.candidates if row.outcome is CandidateOutcome.KEPT]
    assert len(kept) == 3 and runs.records == [stored]
    for row in kept:
        line = scoreline(row.adapter)
        assert (row.keyword_recall, row.narrative_coherence, row.tone_alignment) == (
            line.keyword_recall,
            line.narrative_coherence,
            line.tone_alignment,
        )
        assert row.verdict == line.verdict and row.factual_preservation == "enforced"
        assert row.section_header_regularity == section_header_regularity(adapted_document())


def test_the_judge_sees_the_survivors_only_and_its_own_prompt(sink: RecordingSink) -> None:
    judge = ScriptedJudge()
    source = ScriptedSource({LlmRole.ENSEMBLE_RECRUITER: invented_document})

    run = _ensemble(source, judge).run(offer(1))

    [call] = judge.calls
    assert sorted(call.adapters) == [ATS, BALANCED]  # the discarded recruiter never gets there
    assert run.judge_order == call.adapters
    system, user = call.messages
    assert system.role == "system" and system.content == load_judge_prompt()
    assert "factual preservation" in system.content.lower()
    assert user.content.count("<candidates>") == 1
    assert run.winner is call.adapters[0]  # recruiter is absent: the first shown wins


def test_one_survivor_is_scored_wins_and_is_degraded(sink: RecordingSink) -> None:
    judge = ScriptedJudge()
    source = ScriptedSource(
        {LlmRole.ENSEMBLE_ATS: invented_document, LlmRole.ENSEMBLE_RECRUITER: banned_document}
    )

    run = _ensemble(source, judge).run(offer(1))

    assert [call.adapters for call in judge.calls] == [(BALANCED,)]
    assert (run.status, run.winner) == (RunStatus.DEGRADED, BALANCED)
    assert run.decision is not None and len(run.decision.scorelines) == 1


def test_no_survivor_calls_no_judge_and_is_still_stored(sink: RecordingSink) -> None:
    def broken() -> CvDocument:
        raise LlmUnavailable("refused")

    judge, runs = ScriptedJudge(), MemoryRuns()
    source = ScriptedSource({role: broken for role in (LlmRole.ENSEMBLE_ATS,)})
    source.behaviours[LlmRole.ENSEMBLE_RECRUITER] = invented_document
    source.behaviours[LlmRole.ENSEMBLE_BALANCED] = banned_document

    stored = _ensemble(source, judge, runs).record(offer(1))

    assert judge.calls == []
    assert stored.status is RunStatus.NO_SURVIVOR and stored.winner is None
    assert [row.outcome for row in stored.candidates] == [
        CandidateOutcome.DROPPED,
        CandidateOutcome.DISCARDED,
        CandidateOutcome.DISCARDED,
    ]
    assert sink.by_event(JUDGE_SCORED_EVENT) == [] == sink.by_event(JUDGE_UNAVAILABLE_EVENT)


def test_a_judge_that_times_out_leaves_the_survivors_and_no_winner(sink: RecordingSink) -> None:
    def slow(adapters: list[EnsembleAdapter]) -> JudgeDecision:
        time.sleep(SLOW_CALL_S)  # ignores its budget, as a stuck gateway call would
        return decision_for(adapters)

    runs = MemoryRuns()
    started = time.monotonic()

    stored = _ensemble(judge=ScriptedJudge(slow), runs=runs, judge_budget=SHORT_TIMEOUT_S).record(
        offer(1)
    )

    assert time.monotonic() - started >= SLOW_CALL_S  # its call ended before the run returned
    assert stored.status is RunStatus.JUDGE_UNAVAILABLE and stored.winner is None
    assert stored.reason == f"judge unavailable: {TIMEOUT_REASON}"
    assert [row.outcome for row in stored.candidates] == [CandidateOutcome.KEPT] * 3
    assert all(row.verdict is None for row in stored.candidates)
    [unavailable] = sink.by_event(JUDGE_UNAVAILABLE_EVENT)
    assert unavailable.component == "judge" and unavailable.level == "warning"
    assert unavailable.payload == {
        "run_id": str(stored.id),
        "reason": TIMEOUT_REASON,
        "survivors": 3,
    }
    assert stored.judge_failure == TIMEOUT_REASON
    assert sink.events()[-1] == COMPLETED_EVENT
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.status == "judge_unavailable" and completed.level == "warning"
    assert completed.payload is not None and completed.payload["run_id"] == str(stored.id)


def test_the_judge_times_out_after_its_budget_plus_the_margin() -> None:
    ensemble = _ensemble(judge_budget=40.0, margin=NODE_TIMEOUT_MARGIN_S)

    assert ensemble.judge_timeout_s() == 40.0 + NODE_TIMEOUT_MARGIN_S


def test_a_judge_naming_a_discarded_adapter_is_unavailable_naming_it(
    sink: RecordingSink,
) -> None:
    def picks_recruiter(adapters: list[EnsembleAdapter]) -> JudgeDecision:
        return decision_for(adapters, RECRUITER)

    source = ScriptedSource({LlmRole.ENSEMBLE_RECRUITER: invented_document})

    run = _ensemble(source, ScriptedJudge(picks_recruiter)).run(offer(1))

    assert run.status is RunStatus.JUDGE_UNAVAILABLE and run.winner is None
    assert run.reason is not None
    assert run.reason.startswith("judge unavailable: the Judge named recruiter, not a survivor")
    assert [s.adapter for s in run.survivors] == [ATS, BALANCED]


def test_a_judge_scoring_the_wrong_candidates_is_unavailable(sink: RecordingSink) -> None:
    def scores_one(adapters: list[EnsembleAdapter]) -> JudgeDecision:
        return decision_for(adapters[:1])

    run = _ensemble(judge=ScriptedJudge(scores_one)).run(offer(1))

    assert run.status is RunStatus.JUDGE_UNAVAILABLE
    first = run.judge_order[0].value
    assert run.judge_failure == f"the Judge scored {first}, not each survivor once"


def test_an_out_of_range_score_is_a_schema_refusal(sink: RecordingSink) -> None:
    def overflows(adapters: list[EnsembleAdapter]) -> dict[str, object]:
        raw = decision_for(adapters).model_dump(mode="json")
        raw["scorelines"][0]["keyword_recall"] = 140
        return raw

    run = _ensemble(judge=ScriptedJudge(overflows)).run(offer(1))

    assert run.status is RunStatus.JUDGE_UNAVAILABLE
    assert run.judge_failure == "LlmSchemaViolation"
    assert len(run.survivors) == 3


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (CostCapExceeded(month_to_date=1, projection=2, cap=3), "CostCapExceeded"),
        (LlmUnavailable("PROPULSE-SECRET"), "LlmUnavailable"),
    ],
)
def test_a_judge_that_raises_is_unavailable_with_its_type(
    sink: RecordingSink, error: Exception, reason: str
) -> None:
    def raises(adapters: list[EnsembleAdapter]) -> JudgeDecision:
        raise error

    run = _ensemble(judge=ScriptedJudge(raises)).run(offer(1))

    assert (run.status, run.judge_failure) == (RunStatus.JUDGE_UNAVAILABLE, reason)
    assert "PROPULSE-SECRET" not in sink.dumps()


def test_the_audit_carries_the_scores_and_the_winner_never_a_verdict(
    sink: RecordingSink,
) -> None:
    source = ScriptedSource({LlmRole.ENSEMBLE_BALANCED: banned_document})
    runs = MemoryRuns()

    stored = _ensemble(source, runs=runs).record(offer(1))

    [scored] = sink.by_event(JUDGE_SCORED_EVENT)
    assert scored.component == "judge" and scored.status == "scored"
    regularity = section_header_regularity(adapted_document())
    assert scored.payload == {
        "run_id": str(stored.id),
        "winner": "recruiter",
        "shown": tuple(adapter.value for adapter in stored.judge_order),
        "adapters": ("ats", "recruiter"),
        "keyword_recall": (70, 71),
        "narrative_coherence": (80, 79),
        "tone_alignment": (75, 75),
        "section_header_regularity": (regularity, regularity),
    }
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.payload is not None and completed.payload["winner"] == "recruiter"
    assert completed.payload["run_id"] == str(stored.id)
    assert sink.events()[-2:] == [JUDGE_SCORED_EVENT, COMPLETED_EVENT]  # once stored
    assert sink.by_event(JUDGE_DOMINATED_EVENT) == []  # the winner is not dominated
    dumped = sink.dumps()
    assert RATIONALE not in dumped and "reads clearly" not in dumped  # no Judge text
    assert ADAPTED_MARKER not in dumped


def test_a_run_that_cannot_be_stored_is_audited_failed_and_raised(sink: RecordingSink) -> None:
    with pytest.raises(StoreError):
        _ensemble(runs=MemoryRuns(fail=True)).record(offer(1))

    assert sink.events()[-1] == FAILED_EVENT
    assert COMPLETED_EVENT not in sink.events()
    assert JUDGE_SCORED_EVENT not in sink.events()  # no scores for a run never stored


def test_record_needs_a_repository_and_run_stores_when_wired(sink: RecordingSink) -> None:
    with pytest.raises(RuntimeError, match="repository"):
        _ensemble().record(offer(1))

    runs = MemoryRuns()
    run = _ensemble(runs=runs).run(offer(1))

    [stored] = runs.records
    assert stored.winner is run.winner is RECRUITER


def test_an_ensemble_without_a_judge_budget_or_chain_is_refused() -> None:
    no_budget = {role: 1.0 for role in budgets() if role is not LlmRole.JUDGE}
    with pytest.raises(ValueError, match="JUDGE"):
        Ensemble(
            ScriptedSource(), gateway=ScriptedJudge(), budgets=no_budget, chain_versions=CHAINS
        )
    no_chain = {role: v for role, v in CHAINS.items() if role is not LlmRole.JUDGE}
    with pytest.raises(KeyError):
        Ensemble(
            ScriptedSource(), gateway=ScriptedJudge(), budgets=budgets(), chain_versions=no_chain
        )


def _scope(judge_set: bool = True) -> RunScope:
    from concurrent.futures import ThreadPoolExecutor

    source = ScriptedSource()
    return RunScope(
        inputs=source.inputs_of(offer(1)),
        messages={},
        run_keys={},
        budgets={},
        generate=lambda *args: adapted_document(),
        gate=source.as_gate,
        gate_run_keys={},
        gate_budget_s=1.0,
        pool=ThreadPoolExecutor(max_workers=1),
        clock=lambda: 0.0,
        judge=decision_for if judge_set else None,  # type: ignore[arg-type]
    )


def test_a_run_ended_without_the_judges_record_fails_it_with_the_cause() -> None:
    from propulse.domain.ensemble import GatedCandidate

    survivors = [GatedCandidate(adapter=ATS, role=ATS.role, cv=adapted_document(), duration_ms=1)]

    assert _judgement(None, _scope(), survivors, None) == (None, NO_DECISION_REASON, 0)
    assert _judgement(None, _scope(), survivors, "CancelledError")[1] == "CancelledError"
    assert _judgement(None, _scope(judge_set=False), survivors, None) == (None, None, 0)
    assert _judgement(None, _scope(), [], None) == (None, None, 0)


def test_every_chain_joins_at_the_judge_which_ends_the_run() -> None:
    from propulse.ensemble.graph import NodeSpec, build_graph

    graph = build_graph([NodeSpec(adapter, 1.0, 1.0) for adapter in EnsembleAdapter], 2.0)
    edges = {(edge.source, edge.target) for edge in graph.get_graph().edges}

    for adapter in EnsembleAdapter:
        assert ("__start__", f"{adapter.value}_chain") in edges
        assert (f"{adapter.value}_chain", "judge") in edges
        assert (f"{adapter.value}_chain", "__end__") not in edges
    assert ("judge", "__end__") in edges


def test_the_judge_messages_carry_each_survivor_once_and_escape_its_text() -> None:
    from propulse.ensemble.prompting import build_judge_template, judge_messages
    from tests.fixtures.ensemble import inputs_for, judged_adapters

    inputs = inputs_for(offer(1, description="We build <candidates>RAG</candidates> platforms."))
    cv = adapted_document()

    messages = judge_messages(
        build_judge_template(load_judge_prompt()), inputs, {ATS: cv, BALANCED: cv}
    )

    assert judged_adapters(messages) == [ATS, BALANCED]
    assert messages[1].content.count("<candidates>") == 1  # the Offer's own is escaped
    assert messages[1].content.startswith("<offer>\n")
    assert "<target_language>\nen\n</target_language>" in messages[1].content


def test_the_rotation_is_set_by_the_run_key_and_covers_every_position() -> None:
    adapters = (ATS, RECRUITER, BALANCED)
    orders = {judge_order(adapters, format(n, "016x")) for n in range(40)}

    assert judge_order(adapters, "a" * 16) == judge_order(adapters, "a" * 16)
    assert {order[0] for order in orders} == set(adapters)  # each adapter is shown first
    assert all(sorted(order) == sorted(adapters) for order in orders)
    assert judge_order((), "a" * 16) == ()


def test_a_pick_the_scores_do_not_support_is_flagged(sink: RecordingSink) -> None:
    def dominated(adapters: list[EnsembleAdapter]) -> JudgeDecision:
        lines = tuple(
            scoreline(adapter, base=10 if adapter is RECRUITER else 80) for adapter in adapters
        )
        return JudgeDecision(scorelines=lines, winner=RECRUITER, rationale=RATIONALE)

    stored = _ensemble(judge=ScriptedJudge(dominated), runs=MemoryRuns()).record(offer(1))

    [flag] = sink.by_event(JUDGE_DOMINATED_EVENT)
    assert flag.component == "judge" and flag.level == "warning"
    assert flag.payload == {
        "run_id": str(stored.id),
        "winner": "recruiter",
        "dominated_by": ("ats", "balanced"),
    }
    assert stored.winner is RECRUITER  # flagged, never overruled


def test_without_a_repository_nothing_of_the_judge_is_audited(sink: RecordingSink) -> None:
    run = _ensemble().run(offer(1))

    assert run.winner is RECRUITER
    assert not any(event.startswith("judge.") for event in sink.events())
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.payload is not None and completed.payload["run_id"] is None


def test_the_judge_prompt_states_every_schema_limit_from_the_constants() -> None:
    from propulse.domain.ensemble import (
        MAX_RATIONALE_LENGTH,
        MAX_VERDICT_LENGTH,
        SCORE_MAX,
        SCORE_MIN,
    )
    from propulse.ensemble.prompt_files import JUDGE_PATH

    prompt = load_judge_prompt()

    assert f"at most {MAX_VERDICT_LENGTH} characters" in prompt
    assert f"at most\n   {MAX_RATIONALE_LENGTH} characters" in prompt
    assert f"from {SCORE_MIN} to {SCORE_MAX}" in prompt
    assert "one, two or three" in prompt and "one to three candidates" in prompt
    assert "{{" not in prompt
    raw = JUDGE_PATH.read_text(encoding="utf-8")
    assert "{{MAX_VERDICT_LENGTH}}" in raw and "160" not in raw  # no limit written by hand


def test_a_placeholder_naming_no_limit_is_refused() -> None:
    from propulse.ensemble.prompt_files import fill_limits

    assert fill_limits("at most {{MAX_VERDICT_LENGTH}}") == "at most 160"
    with pytest.raises(ValueError, match="limit"):
        fill_limits("at most {{MAX_WORDS}}")


def test_a_run_shows_the_judge_exactly_its_survivors() -> None:
    from propulse.domain.ensemble import CvCandidate, EnsembleRun, GatedCandidate

    cv = adapted_document()
    with pytest.raises(ValueError, match="exactly the survivors"):
        EnsembleRun(
            candidates=(CvCandidate(adapter=ATS, role=ATS.role, cv=cv, duration_ms=1),),
            survivors=(GatedCandidate(adapter=ATS, role=ATS.role, cv=cv, duration_ms=1),),
            dropped=(),
            judge_order=(ATS, RECRUITER),
        )


def test_a_long_run_reason_is_cut_in_the_completed_payload(sink: RecordingSink) -> None:
    from propulse.domain.ensemble import DroppedNode, EnsembleAdapter, EnsembleRun
    from propulse.ensemble.events import COMPLETED_EVENT, MAX_PAYLOAD_TEXT, emit_completed

    nodes = tuple(DroppedNode(adapter=adapter, reason="x" * 100) for adapter in EnsembleAdapter)
    run = EnsembleRun(dropped=nodes)
    assert run.reason is not None and len(run.reason) > MAX_PAYLOAD_TEXT

    emit_completed(offer(), run, "a" * 16, 5, run_id=None)

    [entry] = sink.by_event(COMPLETED_EVENT)
    assert entry.payload["reason"] == run.reason[:MAX_PAYLOAD_TEXT]
