"""The Ensemble's LangGraph graph: three adapter nodes, run at once, each with a timeout (AD-12).

``START`` fans out to one node per adapter, and every node joins at ``END``. Each node is
async, so LangGraph can enforce its timeout (``add_node(..., timeout=...)``, which LangGraph
supports for async nodes only). The node hands its one gateway call to a worker thread, in a
copy of its context, so a tracing run tree active in the node is the call's parent (AD-32).

In a trace viewer the graph run is named ``ensemble``, each node run after its adapter, and
each gateway call after its role. A dropped node's run ends in error: a node that raised names
its error, and a node LangGraph cancelled at its timeout ends with :class:`NodeDropped`, whose
message is the reason ``timeout``; its error handler's run, beside it, records the drop.

A node's timeout is its role's call budget plus a margin, so the gateway's own deadline ends a
slow call first and the node timeout is only a safety net. A node that times out or raises
reaches its error handler, which records it as dropped with the reason ``timeout`` or the
error's type, and the other nodes run on. No retry policy is set, so a node is never run
again; its gateway call retries as its ``models.toml`` row allows. LangGraph 1.2.12 still
raises a handled error again once the run ends when several nodes ran in the step, so the run
is streamed (``stream_mode="updates"``) and folded from what each node and handler wrote; that
final error is ignored once every adapter is accounted for, and otherwise names the reason of
the adapters it left out.

The state carries metadata only (adapter, duration, output hash): the inputs, the messages and
the candidate CVs live in the run's :class:`RunScope`, the graph's runtime context, which is
never traced, so a graph span never holds CV or Offer text.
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

from propulse.domain.adaptation import AdaptInputs
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    TIMEOUT_REASON,
    CvCandidate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
)
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole

GRAPH_NAME: Final = "ensemble"
"""The graph's name, hence the root run's name in a trace viewer."""
NO_CANDIDATE_REASON: Final = "no_candidate"
"""The reason of an adapter the run ended without accounting for, and without an error."""
_MS_PER_S: Final = 1000
TIMEOUT_TOLERANCE_S: Final = 0.05
"""How early a node's timeout may fire and still count as that timeout, in seconds."""

type Generate = Callable[[AdaptInputs, list[ChatMessage], str, LlmRole, float], CvDocument]
"""One adapter call: the inputs, the messages, the run key, the role and the budget."""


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


class EnsembleState(TypedDict):
    """The graph's state: the nodes done and the nodes dropped, each list merged by addition."""

    completed: Annotated[list[NodeDone], operator.add]
    dropped: Annotated[list[DroppedNode], operator.add]


@dataclass(frozen=True, slots=True)
class NodeSpec:
    """One adapter node: its adapter and its timeout, in seconds."""

    adapter: EnsembleAdapter
    timeout_s: float


@dataclass(frozen=True, slots=True)
class RunScope:
    """One run's context, injected as the graph's runtime context and never traced.

    ``started`` and ``outputs`` are this run's own sinks: each node writes its own key only.

    Attributes:
        inputs: The run's inputs, shared by every node.
        messages: Each adapter's messages.
        run_keys: Each adapter's run key, under which its call is recorded.
        budgets: Each adapter's call budget, in seconds.
        generate: Makes one adapter call through the gateway.
        pool: Runs the blocking gateway calls; a timed-out call finishes there on its own.
        clock: A monotonic clock, in seconds.
        started: When each node started, by the clock.
        outputs: Each candidate CV, by adapter.
    """

    inputs: AdaptInputs
    messages: Mapping[EnsembleAdapter, list[ChatMessage]]
    run_keys: Mapping[EnsembleAdapter, str]
    budgets: Mapping[EnsembleAdapter, float]
    generate: Generate
    pool: Executor
    clock: Callable[[], float]
    started: dict[EnsembleAdapter, float] = field(default_factory=dict)
    outputs: dict[EnsembleAdapter, CvDocument] = field(default_factory=dict)

    def elapsed_ms(self, adapter: EnsembleAdapter) -> int:
        """Milliseconds since the adapter's node started; 0 when it never started."""
        started = self.started.get(adapter)
        if started is None:
            return 0
        return max(0, round((self.clock() - started) * _MS_PER_S))


class NodeDropped(Exception):  # noqa: N818 - it names what happened to the node
    """Ends the run of a node LangGraph cancelled at its timeout, naming the drop reason.

    LangGraph has already raised its own timeout error to the node's error handler and
    abandoned the node's task, so nothing catches this: it exists so the node's run, hence its
    span in a trace viewer, ends in error with the reason (story 4.9) instead of a bare
    cancellation. The message is the reason only.
    """


type EnsembleGraph = CompiledStateGraph[EnsembleState, RunScope, EnsembleState, EnsembleState]
type NodeUpdate = dict[str, list[NodeDone]]
type DropUpdate = dict[str, list[DroppedNode]]


def drop_reason(error: BaseException) -> str:
    """``timeout`` for a node timeout, else the error's type name; never its message."""
    return TIMEOUT_REASON if isinstance(error, NodeTimeoutError) else type(error).__name__


def _timed_out(begun: float, timeout_s: float) -> bool:
    """Whether the node's own timeout has elapsed since ``begun``, by the event loop's clock.

    The loop may fire a timer up to its clock resolution early, hence the tolerance.
    """
    return time.monotonic() - begun >= timeout_s - TIMEOUT_TOLERANCE_S


def _adapter_node(
    adapter: EnsembleAdapter, timeout_s: float
) -> Callable[..., Awaitable[NodeUpdate]]:
    """The adapter's node: one gateway call in a worker thread, in a copy of this context.

    A cancellation that arrives once the node's own timeout has elapsed is LangGraph dropping
    it: the node's run then ends with :class:`NodeDropped`. Any other cancellation (the whole
    run cancelled, a peer's failure) is raised unchanged.
    """

    async def node(state: EnsembleState, *, runtime: Runtime[RunScope]) -> NodeUpdate:
        begun = time.monotonic()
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
        context = contextvars.copy_context()  # the active run tree parents the gateway span
        loop = asyncio.get_running_loop()
        try:
            candidate = await loop.run_in_executor(scope.pool, context.run, call)
        except asyncio.CancelledError:
            if not _timed_out(begun, timeout_s):
                raise  # not this node's timeout: the cancellation stands
            raise NodeDropped(TIMEOUT_REASON) from None  # its run names the reason
        scope.outputs[adapter] = candidate
        done = NodeDone(
            adapter=adapter,
            duration_ms=scope.elapsed_ms(adapter),
            output_hash=short_hash(candidate.model_dump_json()),
        )
        return {"completed": [done]}

    node.__name__ = adapter.value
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


def build_graph(specs: Sequence[NodeSpec]) -> EnsembleGraph:
    """Compile the graph: ``START`` fans out to one node per spec, each joining at ``END``.

    Args:
        specs: The adapter nodes, each with its timeout.

    Returns:
        The compiled graph, named :data:`GRAPH_NAME`; it holds no run's data.
    """
    builder = StateGraph(EnsembleState, context_schema=RunScope)
    for spec in specs:
        name = spec.adapter.value
        builder.add_node(
            name,
            _adapter_node(spec.adapter, spec.timeout_s),
            timeout=spec.timeout_s,
            error_handler=_drop_handler(spec.adapter),
            metadata={"adapter": name, "role": spec.adapter.role.value},
        )
        builder.add_edge(START, name)
        builder.add_edge(name, END)
    return builder.compile(name=GRAPH_NAME)


async def _stream(graph: EnsembleGraph, scope: RunScope) -> tuple[list[Any], Exception | None]:
    """Every update the run wrote, and the error it ended with, if any."""
    updates: list[Any] = []
    try:
        async for chunk in graph.astream(
            {"completed": [], "dropped": []}, context=scope, stream_mode="updates"
        ):
            updates.append(chunk)
    except Exception as err:  # folded by the caller: a handled node error is raised again
        return updates, err
    return updates, None


def _fold(updates: Iterable[Any]) -> tuple[list[NodeDone], list[DroppedNode]]:
    """The nodes done and dropped, from the updates each node and handler wrote."""
    completed: list[NodeDone] = []
    dropped: list[DroppedNode] = []
    for chunk in updates:
        for written in chunk.values() if isinstance(chunk, dict) else ():
            if isinstance(written, dict):
                completed.extend(written.get("completed", ()))
                dropped.extend(written.get("dropped", ()))
    return completed, dropped


def run_graph(graph: EnsembleGraph, scope: RunScope) -> EnsembleRun:
    """Run the graph once on ``scope``, in a fresh event loop; never raises for a node.

    Args:
        graph: The graph, from :func:`build_graph`, over the adapters of ``scope``.
        scope: The run's context.

    Returns:
        The candidates and the dropped nodes, each in adapter order, every adapter of
        ``scope.messages`` accounted for once.
    """
    updates, error = asyncio.run(_stream(graph, scope))
    completed, dropped = _fold(updates)
    done = {item.adapter: item for item in completed if item.adapter in scope.outputs}
    gone = {item.adapter: item for item in dropped if item.adapter not in done}
    fallback = NO_CANDIDATE_REASON if error is None else drop_reason(getattr(error, "error", error))
    candidates: list[CvCandidate] = []
    missing: list[DroppedNode] = []
    for adapter in EnsembleAdapter:
        if adapter not in scope.messages:
            continue
        if adapter in done:
            candidates.append(
                CvCandidate(
                    adapter=adapter,
                    role=adapter.role,
                    cv=scope.outputs[adapter],
                    duration_ms=done[adapter].duration_ms,
                )
            )
        elif adapter in gone:
            missing.append(gone[adapter])
        else:
            missing.append(
                DroppedNode(adapter=adapter, reason=fallback, duration_ms=scope.elapsed_ms(adapter))
            )
    return EnsembleRun(candidates=tuple(candidates), dropped=tuple(missing))
