"""The Ensemble's LangGraph graph: three adapter→gate chains, run at once, then the Judge.

``START`` fans out to one chain per adapter, and every chain joins at the ``judge`` node, which
then ends the run (story 4.3). A chain is a
compiled subgraph of two nodes, ``<adapter> → <adapter>_gate``: the adapter node writes the
candidate (story 4.1), and the gate node runs the AD-11 gates on it through the
:class:`~propulse.ports.adaptation.CandidateSource` port (story 4.2): one ``CLAIM_EXTRACTOR``
call, then the pure comparator, tone, language and keyword checks. A candidate that fails the
claim, language or tone gate is discarded; a missing keyword only flags it.

The ``judge`` node runs once every chain has ended, on the survivors only: one ``JUDGE`` call
through the gateway scores each survivor and picks the winner (:class:`JudgeDecision`). With no
survivor it calls nothing. A Judge that times out or raises reaches its error handler, and a
pick that is not a survivor, or scorelines that are not one per survivor, are refused
(:func:`~propulse.domain.ensemble.decision_problem`): either way the run is
``judge_unavailable``, its survivors kept and no winner. Its timeout is the ``JUDGE`` call
budget plus the same margin.

Each chain is its own subgraph so the chains run independently: a chain's gate starts as soon
as its own adapter is done, never waiting for a slower adapter. It also keeps a drop out of the
other chains: LangGraph 1.2.12 ends a whole run after a superstep in which several nodes ran
and one was routed to its error handler, so in a flat graph one adapter's timeout would stop
the other adapters' gates. Inside a chain, each superstep runs one node.

Each node is async, so LangGraph can enforce its timeout (``add_node(..., timeout=...)``, which
LangGraph supports for async nodes only). The node hands its one gateway call to a worker
thread, in a copy of its context, so a tracing run tree active in the node is the call's parent
(AD-32). An adapter node's timeout is its role's call budget plus a margin, a gate node's the
``CLAIM_EXTRACTOR`` call budget plus the same margin, so the gateway's own deadline ends a slow
call first and the node timeout is only a safety net.

An adapter node that times out or raises reaches its error handler, which records it as
dropped with the reason ``timeout`` or the error's type; its chain ends there, so no gate runs
for it. A gate node that times out or raises reaches its own handler, which discards the
candidate with ``timeout`` or ``error`` and the error's type. No retry policy is set, so a node
is never run again; its gateway call retries as its ``models.toml`` row allows.

In a trace viewer the graph run is named ``ensemble``. It holds one run per chain node,
``<adapter>_chain``, which holds the chain's own graph run, ``<adapter>_graph`` (LangGraph traces
a subgraph node and the subgraph's run apart), which holds the two node runs, named after the
adapter (``ats``, ``ats_gate``), each holding its gateway call, named after its role
(``ENSEMBLE_ATS``, ``CLAIM_EXTRACTOR``). Beside the chains, the ``judge`` node's run holds its
``JUDGE`` call. A node
LangGraph cancelled at its timeout ends with :class:`NodeDropped`, whose message is the reason
``timeout``; its error handler's run, beside it, records the outcome.

The state carries metadata only (adapter, durations, output hashes, gate names and rule codes,
the winner): the inputs, the messages, the candidate CVs, the gate verdicts and the Judge's
verdicts live in the run's
:class:`RunScope`, the graph's runtime context, which is never traced, so a graph span never
holds CV or Offer text.
"""

import asyncio
import contextvars
import functools
import operator
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import Annotated, Any, Final, TypedDict

from langgraph.errors import NodeError, NodeTimeoutError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.adaptation import AdaptInputs, GatedAttempt
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    GATE_SUFFIX,
    MAX_REASON_LENGTH,
    TIMEOUT_REASON,
    CvCandidate,
    DiscardedCandidate,
    DiscardGate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    GatedCandidate,
    GateFailure,
    JudgeDecision,
    decision_problem,
    gate_failures,
)
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole

GRAPH_NAME: Final = "ensemble"
"""The graph's name, hence the root run's name in a trace viewer."""
CHAIN_SUFFIX: Final = "_chain"
"""A chain's node is named after its adapter, plus this suffix: ``ats_chain``."""
CHAIN_GRAPH_SUFFIX: Final = "_graph"
"""A chain's compiled subgraph, hence its graph run, is named ``<adapter>_graph``."""
NO_CANDIDATE_REASON: Final = "no_candidate"
"""The reason of an adapter the run ended without accounting for, and without an error."""
NO_VERDICT_REASON: Final = "no_verdict"
"""The code of a candidate the run ended without gating, and without an error."""
JUDGE_NODE: Final = "judge"
"""The Judge's node, hence its run's name in a trace viewer."""
NO_DECISION_REASON: Final = "no_decision"
"""Why the Judge gave no decision when the run ended without its record, and without an error."""
_MS_PER_S: Final = 1000
TIMEOUT_TOLERANCE_S: Final = 0.05
"""How early a node's timeout may fire and still count as that timeout, in seconds."""

type Generate = Callable[[AdaptInputs, list[ChatMessage], str, LlmRole, float], CvDocument]
"""One adapter call: the inputs, the messages, the run key, the role and the budget."""
type Gate = Callable[[AdaptInputs, CvDocument, str, float], GatedAttempt]
"""One candidate gated: the inputs, the candidate, the run key its extractor call is recorded
under and that call's budget."""
type Judge = Callable[[Mapping[EnsembleAdapter, CvDocument]], JudgeDecision]
"""The Judge's call on the survivors' gated CVs, by adapter, in adapter order."""


class NodeDone(BaseModel):
    """What a node that produced a candidate writes to the state: metadata, never the CV.

    Attributes:
        adapter: The adapter.
        duration_ms: How long the node ran, in milliseconds.
        output_hash: The candidate's short hash.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    duration_ms: int = Field(ge=0)
    output_hash: str


class JudgeDone(BaseModel):
    """What the Judge node writes to the state: metadata, never a verdict.

    Attributes:
        winner: The survivor it picked; ``None`` when it failed.
        failure: Why it gave no decision; ``None`` when it picked.
        duration_ms: How long the node ran, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    winner: EnsembleAdapter | None = None
    failure: str | None = None
    duration_ms: int = Field(default=0, ge=0)


class EnsembleState(TypedDict):
    """The graph's state, each list merged by addition.

    ``completed`` and ``dropped`` are the adapter nodes done and dropped; ``gated`` the
    candidates that passed their gate, ``discarded`` those it discarded; ``judged`` the Judge's
    outcome.
    """

    completed: Annotated[list[NodeDone], operator.add]
    dropped: Annotated[list[DroppedNode], operator.add]
    gated: Annotated[list[NodeDone], operator.add]
    discarded: Annotated[list[DiscardedCandidate], operator.add]
    judged: Annotated[list[JudgeDone], operator.add]


def empty_state() -> EnsembleState:
    """A run's initial state: nothing done yet."""
    return {"completed": [], "dropped": [], "gated": [], "discarded": [], "judged": []}


@dataclass(frozen=True, slots=True)
class NodeSpec:
    """One adapter chain: its adapter, its adapter node's and its gate node's timeouts (s)."""

    adapter: EnsembleAdapter
    timeout_s: float
    gate_timeout_s: float


@dataclass(frozen=True, slots=True)
class RunScope:
    """One run's context, injected as the graph's runtime context and never traced.

    ``started``, ``gate_started``, ``outputs`` and ``verdicts`` are this run's own sinks: each
    node writes its own adapter's key only.

    Attributes:
        inputs: The run's inputs, shared by every node.
        messages: Each adapter's messages.
        run_keys: Each adapter's run key, under which its adapter call is recorded.
        budgets: Each adapter's call budget, in seconds.
        generate: Makes one adapter call through the gateway.
        gate: Gates one candidate, through the gateway for its extractor call.
        gate_run_keys: Each adapter's gate run key, under which its extractor call is
            recorded (stage ``ensemble:<adapter>:gate``).
        gate_budget_s: The extractor call's budget, in seconds.
        pool: Runs the blocking gateway calls; a timed-out call finishes there on its own.
        clock: A monotonic clock, in seconds.
        started: When each adapter node started, by the clock.
        gate_started: When each gate node started, by the clock.
        outputs: Each candidate CV, by adapter.
        verdicts: Each gated candidate's verdicts, by adapter.
        judge: Makes the Judge's call through the gateway; ``None`` when the graph has no
            ``judge`` node.
        judge_started: When the Judge node started, by the clock; at most one entry.
        decisions: The Judge's decision, once it stands; at most one entry.
    """

    inputs: AdaptInputs
    messages: Mapping[EnsembleAdapter, list[ChatMessage]]
    run_keys: Mapping[EnsembleAdapter, str]
    budgets: Mapping[EnsembleAdapter, float]
    generate: Generate
    gate: Gate
    gate_run_keys: Mapping[EnsembleAdapter, str]
    gate_budget_s: float
    pool: Executor
    clock: Callable[[], float]
    started: dict[EnsembleAdapter, float] = field(default_factory=dict)
    gate_started: dict[EnsembleAdapter, float] = field(default_factory=dict)
    outputs: dict[EnsembleAdapter, CvDocument] = field(default_factory=dict)
    verdicts: dict[EnsembleAdapter, GatedAttempt] = field(default_factory=dict)
    judge: Judge | None = None
    judge_started: list[float] = field(default_factory=list)
    decisions: list[JudgeDecision] = field(default_factory=list)

    def survivor_cvs(self) -> dict[EnsembleAdapter, CvDocument]:
        """Each survivor's gated CV, in adapter order: what the Judge sees."""
        return {
            adapter: self.verdicts[adapter].output
            for adapter in EnsembleAdapter
            if adapter in self.verdicts
        }

    def judge_elapsed_ms(self) -> int:
        """Milliseconds since the Judge node started; 0 when it never started."""
        return self._since(self.judge_started[0] if self.judge_started else None)

    def elapsed_ms(self, adapter: EnsembleAdapter) -> int:
        """Milliseconds since the adapter's node started; 0 when it never started."""
        return self._since(self.started.get(adapter))

    def gate_elapsed_ms(self, adapter: EnsembleAdapter) -> int:
        """Milliseconds since the adapter's gate node started; 0 when it never started."""
        return self._since(self.gate_started.get(adapter))

    def _since(self, started: float | None) -> int:
        if started is None:
            return 0
        return max(0, round((self.clock() - started) * _MS_PER_S))


class NodeDropped(Exception):  # noqa: N818 - it names what happened to the node
    """Ends the run of a node LangGraph cancelled at its timeout, naming the reason.

    LangGraph has already raised its own timeout error to the node's error handler and
    abandoned the node's task, so nothing catches this: it exists so the node's run, hence its
    span in a trace viewer, ends in error with the reason (story 4.9) instead of a bare
    cancellation. The message is the reason only.
    """


type EnsembleGraph = CompiledStateGraph[EnsembleState, RunScope, EnsembleState, EnsembleState]
type ChainGraph = CompiledStateGraph[EnsembleState, RunScope, EnsembleState, EnsembleState]
type NodeUpdate = dict[str, list[NodeDone]]
type DropUpdate = dict[str, list[DroppedNode]]
type GateUpdate = dict[str, list[NodeDone]] | dict[str, list[DiscardedCandidate]]
type JudgeUpdate = dict[str, list[JudgeDone]]


def gate_name(adapter: EnsembleAdapter) -> str:
    """The adapter's gate node: ``<adapter>_gate``."""
    return f"{adapter.value}{GATE_SUFFIX}"


def chain_name(adapter: EnsembleAdapter) -> str:
    """The adapter's chain: ``<adapter>_chain``."""
    return f"{adapter.value}{CHAIN_SUFFIX}"


def drop_reason(error: BaseException) -> str:
    """``timeout`` for a node timeout, else the error's type name; never its message."""
    return TIMEOUT_REASON if isinstance(error, NodeTimeoutError) else type(error).__name__


def gate_error(error: BaseException) -> GateFailure:
    """A gate that could not run: ``timeout``, or ``error`` with the error's type."""
    if isinstance(error, NodeTimeoutError):
        return GateFailure(gate=DiscardGate.TIMEOUT)
    return GateFailure(gate=DiscardGate.ERROR, codes=(type(error).__name__,))


def _timed_out(begun: float, timeout_s: float) -> bool:
    """Whether the node's own timeout has elapsed since ``begun``, by the event loop's clock.

    The loop may fire a timer up to its clock resolution early, hence the tolerance.
    """
    return time.monotonic() - begun >= timeout_s - TIMEOUT_TOLERANCE_S


async def _in_worker[T](scope: RunScope, call: Callable[[], T], timeout_s: float) -> T:
    """``call()`` in a worker thread of the run's pool, in a copy of this context.

    A cancellation that arrives once the node's own timeout has elapsed is LangGraph dropping
    the node: it then ends with :class:`NodeDropped`. Any other cancellation (the whole run
    cancelled, a peer's failure) is raised unchanged.
    """
    begun = time.monotonic()
    context = contextvars.copy_context()  # the active run tree parents the gateway span
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(scope.pool, context.run, call)
    except asyncio.CancelledError:
        if not _timed_out(begun, timeout_s):
            raise  # not this node's timeout: the cancellation stands
        raise NodeDropped(TIMEOUT_REASON) from None  # its run names the reason


def _adapter_node(
    adapter: EnsembleAdapter, timeout_s: float
) -> Callable[..., Awaitable[NodeUpdate]]:
    """The adapter's node: one gateway call in a worker thread, in a copy of this context."""

    async def node(state: EnsembleState, *, runtime: Runtime[RunScope]) -> NodeUpdate:
        scope = runtime.context
        scope.started[adapter] = scope.clock()
        call = functools.partial(
            scope.generate,
            scope.inputs,
            scope.messages[adapter],
            scope.run_keys[adapter],
            adapter.role,
            scope.budgets[adapter],
        )
        candidate = await _in_worker(scope, call, timeout_s)
        scope.outputs[adapter] = candidate
        done = NodeDone(
            adapter=adapter,
            duration_ms=scope.elapsed_ms(adapter),
            output_hash=short_hash(candidate.model_dump_json()),
        )
        return {"completed": [done]}

    node.__name__ = adapter.value
    return node


def _gate_node(adapter: EnsembleAdapter, timeout_s: float) -> Callable[..., Awaitable[GateUpdate]]:
    """The adapter's gate node: the AD-11 gates on its candidate, in a worker thread.

    The candidate survives when it passes the claim, language and tone gates; otherwise it is
    discarded, with each gate it failed and that gate's rule codes.
    """

    async def node(state: EnsembleState, *, runtime: Runtime[RunScope]) -> GateUpdate:
        scope = runtime.context
        candidate = scope.outputs.get(adapter)
        if candidate is None:  # its adapter node wrote nothing: nothing to gate
            nothing: list[NodeDone] = []
            return {"gated": nothing}
        scope.gate_started[adapter] = scope.clock()
        call = functools.partial(
            scope.gate,
            scope.inputs,
            candidate,
            scope.gate_run_keys[adapter],
            scope.gate_budget_s,
        )
        gated = await _in_worker(scope, call, timeout_s)
        failures = gate_failures(gated)
        duration_ms = scope.gate_elapsed_ms(adapter)
        if failures:
            discarded = DiscardedCandidate(
                adapter=adapter, failures=failures, gate_duration_ms=duration_ms
            )
            return {"discarded": [discarded]}
        scope.verdicts[adapter] = gated
        done = NodeDone(
            adapter=adapter,
            duration_ms=duration_ms,
            output_hash=short_hash(gated.output.model_dump_json()),
        )
        return {"gated": [done]}

    node.__name__ = gate_name(adapter)
    return node


def _drop_handler(
    adapter: EnsembleAdapter,
) -> Callable[..., DropUpdate]:
    """The adapter's error handler: the node is dropped, with its reason, and never run again."""

    def handler(state: EnsembleState, error: NodeError, runtime: Runtime[RunScope]) -> DropUpdate:
        dropped = DroppedNode(
            adapter=adapter,
            reason=drop_reason(error.error),
            duration_ms=runtime.context.elapsed_ms(adapter),
        )
        return {"dropped": [dropped]}

    return handler


def _discard_handler(
    adapter: EnsembleAdapter,
) -> Callable[..., dict[str, list[DiscardedCandidate]]]:
    """The gate's error handler: the candidate is discarded with ``timeout`` or ``error``."""

    def handler(
        state: EnsembleState, error: NodeError, runtime: Runtime[RunScope]
    ) -> dict[str, list[DiscardedCandidate]]:
        discarded = DiscardedCandidate(
            adapter=adapter,
            failures=(gate_error(error.error),),
            gate_duration_ms=runtime.context.gate_elapsed_ms(adapter),
        )
        return {"discarded": [discarded]}

    return handler


def _judge_node(timeout_s: float) -> Callable[..., Awaitable[JudgeUpdate]]:
    """The Judge's node: one ``JUDGE`` call on the survivors, in a worker thread.

    Without a survivor it calls nothing. A decision that does not stand for the survivors is
    recorded as the Judge's failure, with the reason; one that stands is kept in the scope.
    """

    async def node(state: EnsembleState, *, runtime: Runtime[RunScope]) -> JudgeUpdate:
        scope = runtime.context
        survivors = scope.survivor_cvs()
        if not survivors or scope.judge is None:  # nothing to judge, or no Judge: no call
            nothing: list[JudgeDone] = []
            return {"judged": nothing}
        scope.judge_started.append(scope.clock())
        decision = await _in_worker(scope, functools.partial(scope.judge, survivors), timeout_s)
        problem = decision_problem(decision, list(survivors))
        if problem is not None:
            failed = JudgeDone(failure=problem, duration_ms=scope.judge_elapsed_ms())
            return {"judged": [failed]}
        scope.decisions.append(decision)
        done = JudgeDone(winner=decision.winner, duration_ms=scope.judge_elapsed_ms())
        return {"judged": [done]}

    node.__name__ = JUDGE_NODE
    return node


def _judge_handler(
    state: EnsembleState, error: NodeError, runtime: Runtime[RunScope]
) -> JudgeUpdate:
    """The Judge's error handler: no decision, with ``timeout`` or the error's type."""
    failed = JudgeDone(
        failure=drop_reason(error.error), duration_ms=runtime.context.judge_elapsed_ms()
    )
    return {"judged": [failed]}


def build_chain(spec: NodeSpec) -> ChainGraph:
    """Compile one adapter's chain: ``START → <adapter> → <adapter>_gate → END``.

    A dropped adapter node writes no edge, so its gate never runs.
    """
    adapter = spec.adapter
    metadata = {"adapter": adapter.value, "role": adapter.role.value}
    builder = StateGraph(EnsembleState, context_schema=RunScope)
    builder.add_node(
        adapter.value,
        _adapter_node(adapter, spec.timeout_s),
        timeout=spec.timeout_s,
        error_handler=_drop_handler(adapter),
        metadata=metadata,
    )
    builder.add_node(
        gate_name(adapter),
        _gate_node(adapter, spec.gate_timeout_s),
        timeout=spec.gate_timeout_s,
        error_handler=_discard_handler(adapter),
        metadata={**metadata, "gate": "ad-11"},
    )
    builder.add_edge(START, adapter.value)
    builder.add_edge(adapter.value, gate_name(adapter))
    builder.add_edge(gate_name(adapter), END)
    return builder.compile(name=f"{adapter.value}{CHAIN_GRAPH_SUFFIX}")


def build_graph(specs: Sequence[NodeSpec], judge_timeout_s: float | None = None) -> EnsembleGraph:
    """Compile the graph: ``START`` fans out to one chain per spec, which join at ``judge``.

    Args:
        specs: The adapter chains, each with its nodes' timeouts.
        judge_timeout_s: The ``judge`` node's timeout, in seconds; without it each chain joins
            at ``END`` and nothing is judged.

    Returns:
        The compiled graph, named :data:`GRAPH_NAME`; it holds no run's data.
    """
    builder = StateGraph(EnsembleState, context_schema=RunScope)
    for spec in specs:
        name = chain_name(spec.adapter)
        builder.add_node(
            name,
            build_chain(spec),
            metadata={"adapter": spec.adapter.value, "role": spec.adapter.role.value},
        )
        builder.add_edge(START, name)
        if judge_timeout_s is None:
            builder.add_edge(name, END)
    if judge_timeout_s is not None:
        builder.add_node(
            JUDGE_NODE,
            _judge_node(judge_timeout_s),
            timeout=judge_timeout_s,
            error_handler=_judge_handler,
            metadata={"role": LlmRole.JUDGE.value},
        )
        builder.add_edge([chain_name(spec.adapter) for spec in specs], JUDGE_NODE)
        builder.add_edge(JUDGE_NODE, END)
    return builder.compile(name=GRAPH_NAME)


async def _stream(graph: EnsembleGraph, scope: RunScope) -> tuple[list[Any], Exception | None]:
    """Every update the run wrote, and the error it ended with, if any."""
    updates: list[Any] = []
    try:
        async for chunk in graph.astream(empty_state(), context=scope, stream_mode="updates"):
            updates.append(chunk)
    except Exception as err:  # folded by the caller, never raised for a node
        return updates, err
    return updates, None


@dataclass(frozen=True, slots=True)
class _Folded:
    completed: dict[EnsembleAdapter, NodeDone]
    dropped: dict[EnsembleAdapter, DroppedNode]
    gated: dict[EnsembleAdapter, NodeDone]
    discarded: dict[EnsembleAdapter, DiscardedCandidate]
    judged: JudgeDone | None


def _written(updates: Iterable[Any], key: str) -> list[Any]:
    """Every record each chain wrote under ``key``, in order."""
    found: list[Any] = []
    for chunk in updates:
        for written in chunk.values() if isinstance(chunk, dict) else ():
            if isinstance(written, dict):
                found.extend(written.get(key) or ())
    return found


def _fold(updates: Sequence[Any]) -> _Folded:
    """What each chain wrote, by adapter: the first record of each kind wins."""
    completed: list[NodeDone] = _written(updates, "completed")
    dropped: list[DroppedNode] = _written(updates, "dropped")
    gated: list[NodeDone] = _written(updates, "gated")
    discarded: list[DiscardedCandidate] = _written(updates, "discarded")
    judged: list[JudgeDone] = _written(updates, "judged")
    return _Folded(
        completed={item.adapter: item for item in reversed(completed)},
        dropped={item.adapter: item for item in reversed(dropped)},
        gated={item.adapter: item for item in reversed(gated)},
        discarded={item.adapter: item for item in reversed(discarded)},
        judged=judged[0] if judged else None,
    )


def run_graph(graph: EnsembleGraph, scope: RunScope) -> EnsembleRun:
    """Run the graph once on ``scope``, in a fresh event loop; never raises for a node.

    Args:
        graph: The graph, from :func:`build_graph`, over the adapters of ``scope``.
        scope: The run's context.

    Returns:
        The candidates, the dropped nodes, the survivors and the discarded candidates, each in
        adapter order: every adapter of ``scope.messages`` a candidate or dropped, once, and
        every candidate a survivor or discarded, once; and the Judge's decision or failure,
        when ``scope`` has a Judge and there is a survivor.
    """
    updates, error = asyncio.run(_stream(graph, scope))
    folded = _fold(updates)
    raised = None if error is None else getattr(error, "error", error)
    cause = None if raised is None else drop_reason(raised)
    candidates: list[CvCandidate] = []
    dropped: list[DroppedNode] = []
    survivors: list[GatedCandidate] = []
    discarded: list[DiscardedCandidate] = []
    for adapter in EnsembleAdapter:
        if adapter not in scope.messages:
            continue
        done = folded.completed.get(adapter)
        if done is None or adapter not in scope.outputs:
            dropped.append(
                folded.dropped.get(adapter)
                or DroppedNode(
                    adapter=adapter,
                    reason=cause or NO_CANDIDATE_REASON,
                    duration_ms=scope.elapsed_ms(adapter),
                )
            )
            continue
        candidate = CvCandidate(
            adapter=adapter,
            role=adapter.role,
            cv=scope.outputs[adapter],
            duration_ms=done.duration_ms,
        )
        candidates.append(candidate)
        found = folded.discarded.get(adapter)  # a discard wins over any gated record
        survivor = None if found is not None else _survivor(candidate, folded.gated, scope)
        if survivor is not None:
            survivors.append(survivor)
            continue
        failure = (
            GateFailure(gate=DiscardGate.ERROR, codes=(NO_VERDICT_REASON,))
            if raised is None
            else gate_error(raised)
        )
        record = found or DiscardedCandidate(
            adapter=adapter,
            failures=(failure,),
            gate_duration_ms=scope.gate_elapsed_ms(adapter),
        )
        discarded.append(record.model_copy(update={"duration_ms": candidate.duration_ms}))
    decision, judge_failure, judge_ms = _judgement(folded.judged, scope, survivors, cause)
    return EnsembleRun(
        candidates=tuple(candidates),
        dropped=tuple(dropped),
        survivors=tuple(survivors),
        discarded=tuple(discarded),
        decision=decision,
        judge_failure=judge_failure,
        judge_duration_ms=judge_ms,
    )


def _judgement(
    judged: JudgeDone | None,
    scope: RunScope,
    survivors: Sequence[GatedCandidate],
    cause: str | None,
) -> tuple[JudgeDecision | None, str | None, int]:
    """The Judge's decision or failure, and its node's duration, for these survivors.

    Nothing without a Judge or a survivor. A decision stands only for exactly these survivors;
    a run that ended without the Judge's record fails it with the run's error, or
    :data:`NO_DECISION_REASON`.
    """
    if scope.judge is None or not survivors:
        return None, None, 0
    duration = scope.judge_elapsed_ms() if judged is None else judged.duration_ms
    if judged is not None and judged.failure is not None:
        return None, judged.failure[:MAX_REASON_LENGTH], duration
    if judged is None or not scope.decisions:
        return None, cause or NO_DECISION_REASON, duration
    decision = scope.decisions[0]
    problem = decision_problem(decision, [item.adapter for item in survivors])
    if problem is not None:
        return None, problem, duration
    return decision, None, duration


def _survivor(
    candidate: CvCandidate, records: Mapping[EnsembleAdapter, NodeDone], scope: RunScope
) -> GatedCandidate | None:
    """The candidate as a survivor, its CV as gated, when its gate passed it; else ``None``."""
    gated = records.get(candidate.adapter)
    verdict = scope.verdicts.get(candidate.adapter)
    if gated is None or verdict is None:
        return None
    return GatedCandidate(
        adapter=candidate.adapter,
        role=candidate.role,
        cv=verdict.output,
        duration_ms=candidate.duration_ms,
        missing_keywords=verdict.missing,
        gate_duration_ms=gated.duration_ms,
    )
