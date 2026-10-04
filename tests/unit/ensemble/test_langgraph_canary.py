"""Canary: the LangGraph 1.2.12 behaviour the Ensemble's per-chain subgraphs work around.

In a flat graph, when several nodes run in one superstep and one of them is routed to its
error handler, LangGraph ends the whole run after that superstep, raising the handled error
again: the next superstep (here, the healthy node's follower) never runs. Story 4.2 puts each
adapter→gate pair in its own subgraph so one adapter's drop cannot stop the other gates
(ADR-0011, amendment of 2026-10-03). Inside a subgraph, where a superstep runs one node, the
handled error ends nothing.

If this test fails, LangGraph changed the behaviour: reconsider the subgraphs (and the double
chain span they cost in a trace viewer), then update or remove this canary.
"""

import asyncio
import operator
from typing import Annotated, Any, TypedDict

from langgraph.errors import NodeError
from langgraph.graph import END, START, StateGraph


class _State(TypedDict):
    log: Annotated[list[str], operator.add]


async def _fails(state: _State) -> dict[str, list[str]]:
    raise RuntimeError("down")


async def _works(state: _State) -> dict[str, list[str]]:
    return {"log": ["works"]}


async def _follows(state: _State) -> dict[str, list[str]]:
    return {"log": ["follows"]}


def _handled(state: _State, error: NodeError) -> dict[str, list[str]]:
    return {"log": ["handled"]}


def _run(graph: Any) -> tuple[list[str], BaseException | None]:  # noqa: ANN401 - any graph
    async def stream() -> tuple[list[str], BaseException | None]:
        log: list[str] = []
        try:
            async for chunk in graph.astream({"log": []}, stream_mode="updates"):
                for written in chunk.values():
                    log.extend(written["log"])
        except Exception as err:  # the behaviour under watch
            return log, err
        return log, None

    return asyncio.run(stream())


def test_a_handled_error_in_a_multi_node_superstep_ends_a_flat_run() -> None:
    builder = StateGraph(_State)
    builder.add_node("fails", _fails, error_handler=_handled)
    builder.add_node("works", _works)
    builder.add_node("follows", _follows)
    builder.add_edge(START, "fails")
    builder.add_edge(START, "works")
    builder.add_edge("works", "follows")
    builder.add_edge("fails", END)
    builder.add_edge("follows", END)

    log, error = _run(builder.compile())

    assert sorted(log) == ["handled", "works"]  # "follows" never ran
    assert isinstance(error, RuntimeError)  # the handled error, raised again


def test_inside_a_one_node_superstep_the_handled_error_ends_nothing() -> None:
    builder = StateGraph(_State)
    builder.add_node("fails", _fails, error_handler=_handled)
    builder.add_edge(START, "fails")
    builder.add_edge("fails", END)

    log, error = _run(builder.compile())

    assert log == ["handled"] and error is None
