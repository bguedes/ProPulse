"""Story 4.1: three adapters, one graph, running at once; drops, run keys and audit entries.

The gates of story 4.2 run on every candidate here too: the persona's adapted CV passes them.
"""

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.adaptation import AdaptInputs
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    NODE_TIMEOUT_MARGIN_S,
    TIMEOUT_REASON,
    EnsembleAdapter,
    EnsembleRun,
    ensemble_run_key,
)
from propulse.domain.llm import LlmRole
from propulse.ensemble import Ensemble
from propulse.ensemble.events import (
    COMPLETED_EVENT,
    NODE_COMPLETED_EVENT,
    NODE_DROPPED_EVENT,
    SKIPPED_EVENT,
    STARTED_EVENT,
)
from propulse.ensemble.graph import NO_CANDIDATE_REASON, RunScope, build_graph, run_graph
from propulse.ensemble.prompt_files import config_version, load_judge_prompt, load_prompts
from propulse.ports.errors import (
    LlmUnavailable,
    NoCvImported,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.ensemble import (
    CHAINS,
    ENSEMBLE_ROLES,
    ScriptedJudge,
    ScriptedSource,
    budgets,
)
from tests.fixtures.scoring import offer

BARRIER_WAIT_S = 5.0
SHORT_TIMEOUT_S = 0.3
SLOW_CALL_S = 0.8


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _ensemble(
    source: ScriptedSource, seconds: float = 5.0, *, margin: float = 0.0, **overrides: float
) -> Ensemble:
    return Ensemble(
        source,
        gateway=ScriptedJudge(),
        budgets=budgets(seconds, **overrides),
        chain_versions=CHAINS,
        node_margin_s=margin,
    )


def _adapters(run: EnsembleRun) -> tuple[list[EnsembleAdapter], list[EnsembleAdapter]]:
    return [c.adapter for c in run.candidates], [d.adapter for d in run.dropped]


def test_all_three_succeed_and_run_concurrently(sink: RecordingSink) -> None:
    barrier = threading.Barrier(3, timeout=BARRIER_WAIT_S)  # breaks unless all three overlap

    def together() -> CvDocument:
        barrier.wait()
        return adapted_document()

    source = ScriptedSource({role: together for role in ENSEMBLE_ROLES})

    run = _ensemble(source).run(offer(1))

    assert _adapters(run) == (list(EnsembleAdapter), [])
    assert {c.role for c in run.candidates} == {
        LlmRole.ENSEMBLE_ATS,
        LlmRole.ENSEMBLE_RECRUITER,
        LlmRole.ENSEMBLE_BALANCED,
    }
    starts = [call.started for call in source.calls]
    finishes = [call.finished for call in source.calls]
    assert max(starts) < min(finishes)  # every call started before any finished
    assert all(c.cv == adapted_document() for c in run.candidates)


def test_a_node_that_times_out_is_dropped_not_rerun_and_the_others_kept(
    sink: RecordingSink,
) -> None:
    def slow() -> CvDocument:  # ignores its budget, as a stuck gateway call would
        time.sleep(SLOW_CALL_S)
        return adapted_document()

    source = ScriptedSource({LlmRole.ENSEMBLE_ATS: slow})
    started = time.monotonic()

    run = _ensemble(source, ENSEMBLE_ATS=SHORT_TIMEOUT_S).run(offer(1))

    assert time.monotonic() - started >= SLOW_CALL_S  # it waited for the call to end
    assert len(source.by_role(LlmRole.ENSEMBLE_ATS)) == 1  # ended before run returned, once
    assert sink.events()[-1] == COMPLETED_EVENT  # nothing it started audits after it

    assert _adapters(run) == (
        [EnsembleAdapter.RECRUITER, EnsembleAdapter.BALANCED],
        [EnsembleAdapter.ATS],
    )
    [dropped] = run.dropped
    assert dropped.reason == TIMEOUT_REASON
    assert dropped.duration_ms >= SHORT_TIMEOUT_S * 1000 * 0.9


def test_a_node_times_out_after_its_call_budget_plus_the_margin() -> None:
    ensemble = Ensemble(
        ScriptedSource(), gateway=ScriptedJudge(), budgets=budgets(100.0), chain_versions=CHAINS
    )

    for adapter in EnsembleAdapter:
        assert ensemble.budget_s(adapter) == 100.0
        assert ensemble.node_timeout_s(adapter) == 100.0 + NODE_TIMEOUT_MARGIN_S


def test_a_call_within_its_budget_but_past_a_bare_budget_is_kept(sink: RecordingSink) -> None:
    def slowish() -> CvDocument:
        time.sleep(SHORT_TIMEOUT_S * 2)
        return adapted_document()

    source = ScriptedSource({LlmRole.ENSEMBLE_ATS: slowish})

    run = _ensemble(source, margin=SLOW_CALL_S * 2, ENSEMBLE_ATS=SHORT_TIMEOUT_S).run(offer(1))

    assert run.dropped == ()  # the margin, not the budget, ends a node


def test_a_failure_after_the_inputs_is_audited_and_raised(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    from propulse.ensemble import prompting

    def broken(*args: object) -> object:
        raise RuntimeError("PROPULSE-SECRET: template")

    monkeypatch.setattr(prompting, "adapter_messages", broken)

    with pytest.raises(RuntimeError):
        _ensemble(ScriptedSource()).run(offer(1))

    [failed] = sink.by_event("ensemble.failed")
    assert failed.payload["error_type"] == "RuntimeError"
    assert "PROPULSE-SECRET" not in sink.dumps()
    assert STARTED_EVENT not in sink.events()


def test_the_skip_codes_are_the_baseline_adaptations() -> None:
    from propulse.ensemble.events import SKIP_CODES
    from propulse.pipeline.stages.adapt_events import SKIP_CODES as BASELINE

    assert SKIP_CODES == BASELINE


def test_a_node_that_raises_is_dropped_with_its_error_type(sink: RecordingSink) -> None:
    def refused() -> CvDocument:
        raise LlmUnavailable("PROPULSE-SECRET-MESSAGE: the server refused")

    source = ScriptedSource({LlmRole.ENSEMBLE_RECRUITER: refused})

    run = _ensemble(source).run(offer(1))

    assert _adapters(run) == (
        [EnsembleAdapter.ATS, EnsembleAdapter.BALANCED],
        [EnsembleAdapter.RECRUITER],
    )
    assert run.dropped[0].reason == "LlmUnavailable"
    assert len(source.by_role(LlmRole.ENSEMBLE_RECRUITER)) == 1
    assert "PROPULSE-SECRET-MESSAGE" not in sink.dumps()


def test_when_every_node_fails_every_adapter_is_dropped(sink: RecordingSink) -> None:
    def broken() -> CvDocument:
        raise RuntimeError("down")

    source = ScriptedSource({role: broken for role in ENSEMBLE_ROLES})

    run = _ensemble(source).run(offer(1))

    assert _adapters(run) == ([], list(EnsembleAdapter))
    assert {d.reason for d in run.dropped} == {"RuntimeError"}
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.status == "no_survivor"
    assert completed.level == "error"
    assert source.gate_calls == []  # a dropped adapter's candidate is never gated


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (OfferNotHydrated(1), "offer_not_hydrated"),
        (OfferNotScored(1), "offer_not_scored"),
        (NoCvImported("no CV"), "no_cv_imported"),
    ],
)
def test_a_missing_precondition_is_refused_before_any_call(
    sink: RecordingSink, error: Exception, code: str
) -> None:
    source = ScriptedSource(inputs_error=error)

    with pytest.raises(type(error)):
        _ensemble(source).run(offer(1))

    assert source.calls == []
    [skipped] = sink.by_event(SKIPPED_EVENT)
    assert skipped.status == code
    assert skipped.component == "ensemble"
    assert STARTED_EVENT not in sink.events()


def test_an_unreadable_store_is_audited_and_raised(sink: RecordingSink) -> None:
    source = ScriptedSource(inputs_error=StoreError("PROPULSE-SECRET: disk"))

    with pytest.raises(StoreError):
        _ensemble(source).run(offer(1))

    assert sink.events() == ["ensemble.failed"]
    assert "PROPULSE-SECRET" not in sink.dumps()


def test_each_node_calls_with_its_role_budget_and_run_key(sink: RecordingSink) -> None:
    source = ScriptedSource()
    ensemble = _ensemble(source, 7.0, ENSEMBLE_BALANCED=9.0)
    target = offer(1)

    ensemble.run(target)

    digest = source.inputs_of(target).input_hash()
    for adapter in EnsembleAdapter:
        [call] = source.by_role(adapter.role)
        assert call.budget_s == (9.0 if adapter is EnsembleAdapter.BALANCED else 7.0)
        expected = ensemble_run_key(adapter, target.id, digest, ensemble.config_version)
        assert call.run_key == expected
        assert [m.role for m in call.messages] == ["system", "user"]
    keys = {call.run_key for call in source.calls}
    assert len(keys) == 3  # one key per node: the stage names differ


def test_the_audit_trail_names_each_node_and_holds_no_cv_text(sink: RecordingSink) -> None:
    def refused() -> CvDocument:
        raise LlmUnavailable("refused")

    source = ScriptedSource({LlmRole.ENSEMBLE_BALANCED: refused})
    target = offer(1)

    _ensemble(source).run(target)

    assert sink.events() == [
        STARTED_EVENT,
        NODE_COMPLETED_EVENT,
        NODE_COMPLETED_EVENT,
        NODE_DROPPED_EVENT,
        "ensemble.candidate_kept",
        "ensemble.candidate_kept",
        COMPLETED_EVENT,
    ]
    assert all(entry.component == "ensemble" for entry in sink.entries)
    assert all(entry.offer_id == target.id for entry in sink.entries)
    [ats, recruiter] = sink.by_event(NODE_COMPLETED_EVENT)
    assert ats.payload == {"adapter": "ats", "role": "ENSEMBLE_ATS"}
    assert recruiter.payload == {"adapter": "recruiter", "role": "ENSEMBLE_RECRUITER"}
    assert ats.run_key is not None and ats.output_hash is not None
    assert ats.duration_ms is not None
    [dropped] = sink.by_event(NODE_DROPPED_EVENT)
    assert dropped.payload == {
        "adapter": "balanced",
        "role": "ENSEMBLE_BALANCED",
        "reason": "LlmUnavailable",
    }
    [completed] = sink.by_event(COMPLETED_EVENT)
    assert completed.status == "ok"
    assert completed.payload == {
        "candidates": 2,
        "dropped": 1,
        "survivors": 2,
        "discarded": 0,
        "winner": "recruiter",
        "run_id": None,
    }
    dumped = sink.dumps()
    assert ADAPTED_MARKER not in dumped
    assert target.description is not None and target.description not in dumped


def test_one_survivor_is_degraded(sink: RecordingSink) -> None:
    def broken() -> CvDocument:
        raise RuntimeError("down")

    source = ScriptedSource({LlmRole.ENSEMBLE_ATS: broken, LlmRole.ENSEMBLE_RECRUITER: broken})

    _ensemble(source).run(offer(1))

    assert sink.by_event(COMPLETED_EVENT)[0].status == "degraded"


def test_the_config_version_follows_every_prompt_and_chain() -> None:
    prompts, judge = load_prompts(), load_judge_prompt()
    base = config_version(prompts, CHAINS, judge)

    edited = {**prompts, EnsembleAdapter.RECRUITER: prompts[EnsembleAdapter.RECRUITER] + "\n"}
    rechained = {**CHAINS, LlmRole.ENSEMBLE_ATS: "d" * 16}
    rejudged = {**CHAINS, LlmRole.JUDGE: "d" * 16}

    assert config_version(edited, CHAINS, judge) != base
    assert config_version(prompts, rechained, judge) != base
    assert config_version(prompts, rejudged, judge) != base  # the Judge's model is config
    assert config_version(prompts, CHAINS, judge + "\n") != base  # so is its prompt
    assert _ensemble(ScriptedSource()).config_version == base


@pytest.mark.parametrize("bad", [0.0, -1.0, float("inf"), float("nan")])
def test_a_role_without_a_positive_finite_budget_is_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="ENSEMBLE_RECRUITER"):
        _ensemble(ScriptedSource(), ENSEMBLE_RECRUITER=bad)


def test_a_role_without_a_budget_is_refused() -> None:
    partial = {LlmRole.ENSEMBLE_ATS: 1.0}

    with pytest.raises(ValueError, match="ENSEMBLE_RECRUITER"):
        Ensemble(ScriptedSource(), gateway=ScriptedJudge(), budgets=partial, chain_versions=CHAINS)


def test_the_graph_fans_out_from_start_to_one_chain_per_adapter_joining_at_end() -> None:
    from propulse.ensemble.graph import NodeSpec, build_chain

    graph = build_graph([NodeSpec(adapter, 1.0, 1.0) for adapter in EnsembleAdapter])
    drawn = graph.get_graph()
    edges = {(edge.source, edge.target) for edge in drawn.edges}

    for adapter in EnsembleAdapter:
        assert ("__start__", f"{adapter.value}_chain") in edges
        assert (f"{adapter.value}_chain", "__end__") in edges
        chain = build_chain(NodeSpec(adapter, 1.0, 1.0))
        inner = {(edge.source, edge.target) for edge in chain.get_graph().edges}
        gate = f"{adapter.value}_gate"
        assert inner == {("__start__", adapter.value), (adapter.value, gate), (gate, "__end__")}
    assert ensemble_name(graph) == "ensemble"


def ensemble_name(graph: object) -> str:
    return str(getattr(graph, "name", ""))


def test_an_adapter_left_unaccounted_after_a_clean_run_is_dropped_no_candidate() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from propulse.ensemble.graph import NodeSpec

    inputs = AdaptInputs(
        offer_id=UUID(int=1),
        title="t",
        company="c",
        description="d",
        target_language="en",
        cv_version=1,
        cv_document=adapted_document(),
    )
    graph = build_graph([NodeSpec(EnsembleAdapter.ATS, 1.0, 1.0)])
    pool = ThreadPoolExecutor(max_workers=1)
    scope = RunScope(
        inputs=inputs,
        messages={EnsembleAdapter.ATS: [], EnsembleAdapter.BALANCED: []},
        run_keys={EnsembleAdapter.ATS: "0" * 16, EnsembleAdapter.BALANCED: "1" * 16},
        budgets={EnsembleAdapter.ATS: 1.0, EnsembleAdapter.BALANCED: 1.0},
        generate=lambda *args: adapted_document(),
        gate=ScriptedSource().as_gate,
        gate_run_keys={EnsembleAdapter.ATS: "2" * 16, EnsembleAdapter.BALANCED: "3" * 16},
        gate_budget_s=1.0,
        pool=pool,
        clock=lambda: 0.0,
    )
    try:
        run = run_graph(graph, scope)
    finally:
        pool.shutdown()

    assert [c.adapter for c in run.candidates] == [EnsembleAdapter.ATS]
    assert [s.adapter for s in run.survivors] == [EnsembleAdapter.ATS]
    assert [(d.adapter, d.reason) for d in run.dropped] == [
        (EnsembleAdapter.BALANCED, NO_CANDIDATE_REASON)
    ]


def test_with_tracing_off_nothing_tracing_related_is_built(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    import langsmith
    from langchain_core.tracers.langchain import LangChainTracer
    from langsmith import run_trees

    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING_V2"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(run_trees, "_CLIENT", None)
    getattr(langsmith.utils.get_env_var, "cache_clear")()  # noqa: B009 - an lru_cache
    built: list[str] = []
    real_tracer, real_client = LangChainTracer.__init__, langsmith.Client.__init__

    def tracer(self: LangChainTracer, *args: object, **kwargs: object) -> None:
        built.append("tracer")
        real_tracer(self, *args, **kwargs)  # type: ignore[arg-type]

    def client(self: langsmith.Client, *args: object, **kwargs: object) -> None:
        built.append("client")
        real_client(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(LangChainTracer, "__init__", tracer)
    monkeypatch.setattr(langsmith.Client, "__init__", client)

    run = _ensemble(ScriptedSource()).run(offer(1))

    assert len(run.candidates) == 3
    assert built == []  # no LangChain tracer and no LangSmith client
    assert run_trees._CLIENT is None


def test_importing_and_building_the_ensemble_imports_no_langgraph() -> None:
    script = "\n".join(
        (
            "import sys",
            "for name in ('langgraph', 'langchain_core', 'langsmith', 'opentelemetry'):",
            "    sys.modules[name] = None",
            "from propulse.ensemble import Ensemble",
            "from propulse.ensemble.service import EnsembleService",
            "from tests.fixtures.ensemble import CHAINS, ScriptedJudge, ScriptedSource, budgets",
            "judge = ScriptedJudge()",
            "Ensemble(ScriptedSource(), gateway=judge, budgets=budgets(), chain_versions=CHAINS)",
            "print('ok')",
        )
    )
    root = Path(__file__).resolve().parents[3]
    done = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "ok"


def _cancelled_node(timeout_s: float, cancel_after_s: float) -> BaseException:
    """Run the ATS node, its call hanging, cancel it after ``cancel_after_s``; what it raised."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from propulse.ensemble.graph import _adapter_node, empty_state

    release = threading.Event()
    pool = ThreadPoolExecutor(max_workers=1)
    scope = RunScope(
        inputs=AdaptInputs(
            offer_id=UUID(int=1),
            title="t",
            company="c",
            description="d",
            target_language="en",
            cv_version=1,
            cv_document=adapted_document(),
        ),
        messages={EnsembleAdapter.ATS: []},
        run_keys={EnsembleAdapter.ATS: "0" * 16},
        budgets={EnsembleAdapter.ATS: 1.0},
        generate=lambda *args: (release.wait(5), adapted_document())[1],
        gate=ScriptedSource().as_gate,
        gate_run_keys={EnsembleAdapter.ATS: "2" * 16},
        gate_budget_s=1.0,
        pool=pool,
        clock=time.monotonic,
    )
    node = _adapter_node(EnsembleAdapter.ATS, timeout_s)

    async def run() -> BaseException:
        task = asyncio.ensure_future(node(empty_state(), runtime=SimpleNamespace(context=scope)))
        await asyncio.sleep(cancel_after_s)
        task.cancel()
        try:
            await task
        except BaseException as err:  # what the node ended with
            return err
        raise AssertionError("the node was not cancelled")

    try:
        return asyncio.run(run())
    finally:
        release.set()
        pool.shutdown()


def test_a_node_cancelled_at_its_timeout_ends_naming_the_reason() -> None:
    from propulse.ensemble.graph import NodeDropped

    raised = _cancelled_node(timeout_s=0.1, cancel_after_s=0.2)

    assert isinstance(raised, NodeDropped) and str(raised) == TIMEOUT_REASON


def test_a_node_cancelled_before_its_timeout_stays_cancelled() -> None:
    import asyncio

    raised = _cancelled_node(timeout_s=10.0, cancel_after_s=0.05)

    assert isinstance(raised, asyncio.CancelledError)  # an outer or peer cancellation stands
