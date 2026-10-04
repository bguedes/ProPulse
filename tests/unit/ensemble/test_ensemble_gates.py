"""Story 4.2: every candidate is gated before the Judge sees it; discards audited, never text."""

import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import pytest

from propulse import observability
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    NODE_TIMEOUT_MARGIN_S,
    DiscardGate,
    EnsembleAdapter,
    RunStatus,
    ensemble_gate_run_key,
    ensemble_run_key,
)
from propulse.domain.llm import LlmRole
from propulse.ensemble import Ensemble
from propulse.ensemble.events import (
    CANDIDATE_DISCARDED_EVENT,
    CANDIDATE_KEPT_EVENT,
    COMPLETED_EVENT,
    NODE_COMPLETED_EVENT,
    NODE_DROPPED_EVENT,
    STARTED_EVENT,
)
from propulse.ensemble.graph import RunScope
from propulse.ports.errors import LlmUnavailable
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.ensemble import (
    BANNED,
    CHAINS,
    INVENTED,
    KEYWORD,
    ScriptedJudge,
    ScriptedSource,
    banned_document,
    budgets,
    dashed_document,
    french_document,
    invented_document,
)
from tests.fixtures.scoring import offer

SHORT_S = 0.3
SLOW_S = 0.8

ATS, RECRUITER, BALANCED = EnsembleAdapter


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _ensemble(
    source: ScriptedSource,
    seconds: float = 5.0,
    *,
    extractor: float = 5.0,
    margin: float = 0.0,
    **overrides: float,
) -> Ensemble:
    return Ensemble(
        source,
        gateway=ScriptedJudge(),
        budgets=budgets(seconds, extractor=extractor, **overrides),
        chain_versions=CHAINS,
        node_margin_s=margin,
    )


def _raise() -> CvDocument:
    raise LlmUnavailable("PROPULSE-SECRET: the server refused")


def _slow() -> CvDocument:
    time.sleep(SLOW_S)
    raise AssertionError("the node should have been dropped first")


def test_three_faithful_candidates_all_survive_and_the_run_is_ok(sink: RecordingSink) -> None:
    source = ScriptedSource()
    target = offer(1)
    ensemble = _ensemble(source)

    run = ensemble.run(target)

    assert run.status is RunStatus.OK and run.reason is None
    assert [s.adapter for s in run.survivors] == list(EnsembleAdapter)
    assert run.discarded == () and run.dropped == ()
    assert all(s.missing_keywords == (KEYWORD,) for s in run.survivors)  # flagged, kept
    digest = source.inputs_of(target).input_hash()
    config = ensemble.config_version
    expected = {
        ensemble_gate_run_key(adapter, target.id, digest, config): adapter.role
        for adapter in EnsembleAdapter
    }
    assert {call.run_key: call.role for call in source.gate_calls} == expected  # once each
    generation = {ensemble_run_key(a, target.id, digest, config) for a in EnsembleAdapter}
    assert generation.isdisjoint(expected)  # the ledger tells generation and gate apart
    assert {call.budget_s for call in source.gate_calls} == {5.0}  # the Ensemble's budget
    assert sink.by_event(CANDIDATE_DISCARDED_EVENT) == []
    kept = sink.by_event(CANDIDATE_KEPT_EVENT)
    assert [entry.payload["adapter"] for entry in kept] == ["ats", "recruiter", "balanced"]
    assert {entry.run_key for entry in kept} == set(expected)
    assert all(entry.payload["missing_keywords"] == (KEYWORD,) for entry in kept)
    assert all(entry.level == "info" and entry.output_hash for entry in kept)
    assert [entry.level for entry in sink.by_event(COMPLETED_EVENT)] == ["info"]
    assert ADAPTED_MARKER not in sink.dumps()


def test_the_gate_call_runs_within_the_ensembles_extractor_budget(sink: RecordingSink) -> None:
    source = ScriptedSource()

    _ensemble(source, extractor=7.5).run(offer(1))

    assert {call.budget_s for call in source.gate_calls} == {7.5}


def test_a_fabricating_candidate_is_discarded_by_claims_and_audited(sink: RecordingSink) -> None:
    source = ScriptedSource({LlmRole.ENSEMBLE_RECRUITER: invented_document})
    target = offer(1)

    run = _ensemble(source).run(target)

    assert run.status is RunStatus.OK
    assert [s.adapter for s in run.survivors] == [ATS, BALANCED]
    [discarded] = run.discarded
    assert discarded.adapter is RECRUITER and discarded.gates == ("claims",)
    [failure] = discarded.failures
    assert failure.gate is DiscardGate.CLAIMS
    [code] = failure.codes
    assert code.startswith("fabricated:no_source:")
    assert [c.adapter for c in run.candidates] == list(EnsembleAdapter)  # written, then gated
    [entry] = sink.by_event(CANDIDATE_DISCARDED_EVENT)
    assert entry.component == "ensemble" and entry.status == "discarded"
    assert entry.payload == {
        "adapter": "recruiter",
        "role": "ENSEMBLE_RECRUITER",
        "gates": ("claims",),
        "rule_codes": (f"claims:{code}",),
    }
    recruiter = next(c for c in source.gate_calls if c.role is LlmRole.ENSEMBLE_RECRUITER)
    assert entry.run_key == recruiter.run_key
    assert INVENTED not in sink.dumps() and ADAPTED_MARKER not in sink.dumps()


@pytest.mark.parametrize(
    ("document", "code"),
    [(dashed_document, "em_dash"), (banned_document, f"banned_phrase:{BANNED.lower()}")],
)
def test_a_tone_failure_discards_the_candidate(
    sink: RecordingSink, document: Callable[[], CvDocument], code: str
) -> None:
    source = ScriptedSource({LlmRole.ENSEMBLE_ATS: document})

    run = _ensemble(source).run(offer(1))

    [discarded] = run.discarded
    assert discarded.adapter is ATS and discarded.gates == ("tone",)
    assert discarded.failures[0].codes == (code,)
    assert run.status is RunStatus.OK  # two survivors remain
    assert "\N{EM DASH}" not in sink.dumps()


def test_a_language_failure_discards_the_candidate(sink: RecordingSink) -> None:
    source = ScriptedSource({LlmRole.ENSEMBLE_BALANCED: french_document})

    run = _ensemble(source).run(offer(1))

    [discarded] = run.discarded
    assert discarded.adapter is BALANCED and discarded.gates == ("language",)
    assert discarded.failures[0].codes == ("detected:fr",)


def test_one_survivor_is_degraded_and_the_reason_names_both_others(sink: RecordingSink) -> None:
    source = ScriptedSource(
        {LlmRole.ENSEMBLE_ATS: dashed_document, LlmRole.ENSEMBLE_RECRUITER: _raise}
    )

    run = _ensemble(source).run(offer(1))

    assert run.status is RunStatus.DEGRADED
    assert run.reason == "ats discarded by tone; recruiter dropped: LlmUnavailable"
    assert [s.adapter for s in run.survivors] == [BALANCED]
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.status == "degraded" and completed.level == "warning"
    assert completed.payload == {
        "candidates": 2,
        "dropped": 1,
        "survivors": 1,
        "discarded": 1,
        "winner": "balanced",
        "run_id": None,  # no repository: nothing stored
        "reason": run.reason,
    }
    assert "PROPULSE-SECRET" not in sink.dumps()


def test_no_survivor_when_every_candidate_is_discarded_or_dropped(sink: RecordingSink) -> None:
    source = ScriptedSource(
        {
            LlmRole.ENSEMBLE_ATS: invented_document,
            LlmRole.ENSEMBLE_RECRUITER: banned_document,
            LlmRole.ENSEMBLE_BALANCED: _raise,
        }
    )

    run = _ensemble(source).run(offer(1))

    assert run.status is RunStatus.NO_SURVIVOR and run.survivors == ()
    assert run.reason == (
        "ats discarded by claims; recruiter discarded by tone; balanced dropped: LlmUnavailable"
    )
    assert len(sink.by_event(CANDIDATE_DISCARDED_EVENT)) == 2
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.status == "no_survivor" and completed.level == "error"


def test_a_missing_keyword_only_flags_the_survivor(sink: RecordingSink) -> None:
    run = _ensemble(ScriptedSource()).run(offer(1))

    balanced = run.survivors[-1]
    assert balanced.adapter is BALANCED and balanced.missing_keywords == (KEYWORD,)
    assert run.discarded == ()


def test_a_gate_that_times_out_discards_its_candidate(sink: RecordingSink) -> None:
    source = ScriptedSource(
        gate_behaviours={LlmRole.ENSEMBLE_RECRUITER: lambda: time.sleep(SLOW_S)}
    )

    run = _ensemble(source, extractor=SHORT_S).run(offer(1))

    [discarded] = run.discarded
    assert discarded.adapter is RECRUITER and discarded.gates == ("timeout",)
    assert discarded.failures[0].codes == ()
    assert discarded.gate_duration_ms >= SHORT_S * 1000 * 0.9
    [recruiter] = [c for c in run.candidates if c.adapter is RECRUITER]
    assert discarded.duration_ms == recruiter.duration_ms  # the adapter's, kept beside it
    assert [s.adapter for s in run.survivors] == [ATS, BALANCED]
    assert sink.events()[-1] == COMPLETED_EVENT  # the hung gate ended before the run returned
    [entry] = sink.by_event(CANDIDATE_DISCARDED_EVENT)
    assert entry.payload["rule_codes"] == ("timeout",)


def test_a_gate_that_raises_discards_its_candidate_naming_the_error(sink: RecordingSink) -> None:
    def refused() -> None:
        raise LlmUnavailable("PROPULSE-SECRET: extractor down")

    source = ScriptedSource(gate_behaviours={LlmRole.ENSEMBLE_ATS: refused})

    run = _ensemble(source).run(offer(1))

    [discarded] = run.discarded
    assert discarded.adapter is ATS and discarded.gates == ("error",)
    assert discarded.failures[0].codes == ("LlmUnavailable",)
    [entry] = sink.by_event(CANDIDATE_DISCARDED_EVENT)
    assert entry.payload["rule_codes"] == ("error:LlmUnavailable",)
    assert "PROPULSE-SECRET" not in sink.dumps()


def test_a_dropped_adapter_has_no_gate_and_is_counted_in_the_reason(sink: RecordingSink) -> None:
    source = ScriptedSource(
        {LlmRole.ENSEMBLE_ATS: _slow, LlmRole.ENSEMBLE_RECRUITER: dashed_document}
    )

    run = _ensemble(source, ENSEMBLE_ATS=SHORT_S).run(offer(1))

    assert LlmRole.ENSEMBLE_ATS not in source.gated_roles()
    assert sorted(r.value for r in source.gated_roles() if r) == [
        "ENSEMBLE_BALANCED",
        "ENSEMBLE_RECRUITER",
    ]
    assert run.status is RunStatus.DEGRADED
    assert run.reason == "ats dropped: timeout; recruiter discarded by tone"


def test_each_chain_gates_its_candidate_without_waiting_for_a_slower_adapter(
    sink: RecordingSink,
) -> None:
    def slowish() -> CvDocument:
        time.sleep(SLOW_S)
        return adapted_document()

    source = ScriptedSource({LlmRole.ENSEMBLE_ATS: slowish})

    run = _ensemble(source).run(offer(1))

    assert run.status is RunStatus.OK and len(run.survivors) == 3
    [ats_call] = source.by_role(LlmRole.ENSEMBLE_ATS)
    recruiter_gate = next(c for c in source.gate_calls if c.role is LlmRole.ENSEMBLE_RECRUITER)
    assert recruiter_gate.finished < ats_call.finished  # its chain ran on, alone


def test_the_audit_trail_orders_nodes_then_discards_then_the_outcome(sink: RecordingSink) -> None:
    source = ScriptedSource(
        {LlmRole.ENSEMBLE_RECRUITER: invented_document, LlmRole.ENSEMBLE_BALANCED: _raise}
    )

    _ensemble(source).run(offer(1))

    assert sink.events() == [
        STARTED_EVENT,
        NODE_COMPLETED_EVENT,
        NODE_COMPLETED_EVENT,
        NODE_DROPPED_EVENT,
        CANDIDATE_KEPT_EVENT,
        CANDIDATE_DISCARDED_EVENT,
        COMPLETED_EVENT,
    ]
    [discarded] = sink.by_event(CANDIDATE_DISCARDED_EVENT)
    assert discarded.level == "warning"
    assert all(entry.component == "ensemble" for entry in sink.entries)  # nothing stored


def test_a_gate_node_times_out_after_the_extractor_budget_plus_the_margin() -> None:
    ensemble = Ensemble(
        ScriptedSource(),
        gateway=ScriptedJudge(),
        budgets=budgets(100.0, extractor=40.0),
        chain_versions=CHAINS,
    )

    assert ensemble.gate_timeout_s() == 40.0 + NODE_TIMEOUT_MARGIN_S


def test_an_ensemble_without_an_extractor_budget_is_refused() -> None:
    adapters_only = {
        role: 1.0 for role, _ in budgets().items() if role is not LlmRole.CLAIM_EXTRACTOR
    }

    with pytest.raises(ValueError, match="CLAIM_EXTRACTOR"):
        Ensemble(
            ScriptedSource(), gateway=ScriptedJudge(), budgets=adapters_only, chain_versions=CHAINS
        )


def _scope_with_ats_written() -> RunScope:
    source = ScriptedSource()
    scope = RunScope(
        inputs=source.inputs_of(offer(1)),
        messages={ATS: []},
        run_keys={ATS: "0" * 16},
        budgets={ATS: 1.0},
        generate=lambda *args: adapted_document(),
        gate=source.as_gate,
        gate_run_keys={ATS: "1" * 16},
        gate_budget_s=1.0,
        pool=ThreadPoolExecutor(max_workers=1),
        clock=lambda: 0.0,
    )
    scope.outputs[ATS] = adapted_document()
    return scope


def _written(**records: object) -> list[object]:
    from propulse.ensemble.graph import NodeDone

    done = NodeDone(adapter=ATS, duration_ms=42, output_hash="h" * 16)
    return [{"ats_chain": {"completed": [done], **records}}]


@pytest.mark.parametrize(
    ("error", "gate", "codes"),
    [
        (None, DiscardGate.ERROR, ("no_verdict",)),
        ("timeout", DiscardGate.TIMEOUT, ()),
        (RuntimeError("PROPULSE-SECRET"), DiscardGate.ERROR, ("RuntimeError",)),
    ],
)
def test_a_candidate_left_without_a_gate_record_is_discarded_by_the_cause(
    monkeypatch: pytest.MonkeyPatch, error: object, gate: DiscardGate, codes: tuple[str, ...]
) -> None:
    from langgraph.errors import NodeTimeoutError

    from propulse.ensemble import graph as module

    raised = (
        NodeTimeoutError("ats_gate", 1.0, kind="run", run_timeout=1.0)
        if error == "timeout"
        else error
    )

    async def stream(graph: object, scope: object) -> tuple[list[object], object]:
        return _written(), raised

    monkeypatch.setattr(module, "_stream", stream)
    scope = _scope_with_ats_written()

    run = module.run_graph(object(), scope)  # type: ignore[arg-type]

    [discarded] = run.discarded
    assert discarded.failures[0].gate is gate and discarded.failures[0].codes == codes
    assert discarded.duration_ms == 42 and run.survivors == ()


def test_a_discard_record_wins_over_a_gated_record(monkeypatch: pytest.MonkeyPatch) -> None:
    from propulse.domain.ensemble import DiscardedCandidate, GateFailure
    from propulse.ensemble import graph as module

    tone = GateFailure(gate=DiscardGate.TONE, codes=("em_dash",))
    gated = module.NodeDone(adapter=ATS, duration_ms=5, output_hash="g" * 16)
    discard = DiscardedCandidate(adapter=ATS, failures=(tone,), gate_duration_ms=5)

    async def stream(graph: object, scope: object) -> tuple[list[object], None]:
        return _written(gated=[gated], discarded=[discard]), None

    monkeypatch.setattr(module, "_stream", stream)
    scope = _scope_with_ats_written()
    source = ScriptedSource()
    scope.verdicts[ATS] = source.gate(source.inputs_of(offer(1)), adapted_document(), "k")

    run = module.run_graph(object(), scope)  # type: ignore[arg-type]

    assert run.survivors == ()
    [kept] = run.discarded
    assert kept.failures == (tone,) and kept.duration_ms == 42
