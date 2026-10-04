"""Stories 4.1, 4.9, 4.2 and 4.3 with tracing on: the graph run holds a chain per adapter.

Each chain (its node run, then its subgraph's run) holds its adapter node run, with the
adapter's ``llm`` span, and its gate node run, with the ``CLAIM_EXTRACTOR`` ``llm`` span. The
``judge`` node run sits under the ``ensemble`` root, its ``JUDGE`` ``llm`` span inside. A
dropped node's run ends in error, naming its reason (story 4.9), and no gate runs after it.
"""

import json
import time
from collections.abc import Callable, Sequence

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import BaseModel

from propulse.adapters.llm.gateway import Gateway, ProviderClient
from propulse.config.models import ModelRow, load_model_config
from propulse.config.pricing import load_pricing
from propulse.domain.adaptation import AdaptInputs, GatedAttempt
from propulse.domain.cost import TokenUsage
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import TIMEOUT_REASON, EnsembleAdapter
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.domain.offers import Offer
from propulse.ensemble import Ensemble
from propulse.pipeline.stages.adapt_gate import gate_candidate, generate_candidate
from propulse.ports.llm import LLMGateway
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document, faithful_extractor
from tests.fixtures.cv.fakes import Clock, RecordingSink
from tests.fixtures.ensemble import (
    CHAINS,
    EXTRACT_PROMPT,
    RATIONALE,
    budgets,
    decision_for,
    inputs_for,
    judged_adapters,
)
from tests.fixtures.scoring import offer
from tests.unit.adapters.llm.support import InMemoryLedger, ScriptedProvider
from tests.unit.adapters.tracing.conftest import StartTracing

DESCRIPTION = "PROPULSE-OFFER-4-1: we build RAG platforms for the Paris office."
EXTRACTOR = LlmRole.CLAIM_EXTRACTOR.value
JUDGE = LlmRole.JUDGE.value


class GatewaySource:
    """The adaptation stage's three seams, over a real (traced) gateway."""

    def __init__(self, gateway: LLMGateway) -> None:
        self.gateway = gateway

    def inputs_of(self, target: Offer) -> AdaptInputs:
        return inputs_for(target)

    def generate_candidate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        this_run: str,
        *,
        role: LlmRole,
        budget_s: float | None,
    ) -> CvDocument:
        assert budget_s is not None
        return generate_candidate(self.gateway, inputs, messages, this_run, budget_s, role=role)

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        budget = 5.0 if budget_s is None else budget_s
        return gate_candidate(self.gateway, EXTRACT_PROMPT, inputs, candidate, this_run, budget)


class RoleProvider(ScriptedProvider):
    """The persona's adapted CV for each adapter role, a faithful extraction for the extractor.

    The ``hang`` role's call sleeps ``hang_s`` first.
    """

    def __init__(self, *, hang: LlmRole | None = None, hang_s: float = 0.0) -> None:
        super().__init__()
        self.hang = hang
        self.hang_s = hang_s

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        if self.hang is not None and row.name == self.hang.value:
            time.sleep(self.hang_s)
        on_usage(TokenUsage(input_tokens=10, output_tokens=5))
        if row.name == EXTRACTOR:
            return faithful_extractor(messages).model_dump_json()
        if row.name == JUDGE:
            return decision_for(judged_adapters(messages)).model_dump_json()
        return adapted_document().model_dump_json()


def _gateway(provider: ProviderClient, on_call: Callable[..., None]) -> Gateway:
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: provider,
        Provider.ANTHROPIC: ScriptedProvider(),
    }
    return Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        clock=Clock(),
        on_call=on_call,
    )


def _parent(span: ReadableSpan) -> int | None:
    return None if span.parent is None else span.parent.span_id


def _span_id(span: ReadableSpan) -> int:
    assert span.context is not None
    return span.context.span_id


def test_the_graph_run_holds_each_chain_its_node_and_gate_each_their_llm_span(
    start_tracing: StartTracing, exporter: InMemorySpanExporter, sink: RecordingSink
) -> None:
    tracing = start_tracing()
    gateway = _gateway(RoleProvider(), tracing.record)
    traced = tracing.wrap(gateway)
    ensemble = Ensemble(
        GatewaySource(traced), gateway=traced, budgets=budgets(), chain_versions=CHAINS
    )

    run = ensemble.run(offer(1, description=DESCRIPTION))
    tracing.flush()

    assert len(run.candidates) == 3 and len(run.survivors) == 3
    spans = list(exporter.get_finished_spans())
    by_id = {_span_id(span): span for span in spans}
    [root] = [span for span in spans if span.name == "ensemble"]
    extractions = [s for s in spans if s.name == EXTRACTOR]
    assert len(extractions) == 3
    for adapter in EnsembleAdapter:
        [chain] = [s for s in spans if s.name == f"{adapter.value}_chain"]
        [subgraph] = [s for s in spans if s.name == f"{adapter.value}_graph"]
        [node] = [s for s in spans if s.name == adapter.value]
        [gate] = [s for s in spans if s.name == f"{adapter.value}_gate"]
        assert _parent(chain) == _span_id(root)  # the chain node run is in the graph run
        assert _parent(subgraph) == _span_id(chain)  # the chain's own graph run in it
        assert _parent(node) == _span_id(subgraph)  # its adapter node in its chain
        assert _parent(gate) == _span_id(subgraph)  # its gate node beside it
        [llm] = [s for s in spans if s.name == adapter.role.value]
        assert _parent(llm) == _span_id(node)  # the model call is in its node
        assert dict(llm.attributes or {})["langsmith.span.kind"] == "llm"
        [extractor] = [s for s in extractions if _parent(s) == _span_id(gate)]
        assert dict(extractor.attributes or {})["langsmith.span.kind"] == "llm"
    [judge] = [s for s in spans if s.name == "judge"]
    assert _parent(judge) == _span_id(root)  # the Judge node sits under the root
    [judge_llm] = [s for s in spans if s.name == JUDGE]
    assert _parent(judge_llm) == _span_id(judge)  # its model call inside it
    assert dict(judge_llm.attributes or {})["langsmith.span.kind"] == "llm"
    assert run.winner is EnsembleAdapter.RECRUITER
    assert _parent(root) is None or _parent(root) not in by_id
    dumped = json.dumps([dict(span.attributes or {}) for span in spans], default=str)
    assert ADAPTED_MARKER not in dumped  # no CV text in any span, the graph's included
    assert "PROPULSE-OFFER-4-1" not in dumped
    assert RATIONALE not in dumped  # nor the Judge's text


def test_a_dropped_node_ends_in_error_naming_its_reason_and_has_no_gate(
    start_tracing: StartTracing, exporter: InMemorySpanExporter, sink: RecordingSink
) -> None:
    tracing = start_tracing()
    gateway = _gateway(RoleProvider(hang=LlmRole.ENSEMBLE_ATS, hang_s=0.6), tracing.record)
    traced = tracing.wrap(gateway)
    ensemble = Ensemble(
        GatewaySource(traced),
        gateway=traced,
        budgets=budgets(0.2),
        chain_versions=CHAINS,
        node_margin_s=0.1,
    )

    run = ensemble.run(offer(1, description=DESCRIPTION))
    tracing.flush()

    assert [item.reason for item in run.dropped] == [TIMEOUT_REASON]
    spans = {span.name: span for span in exporter.get_finished_spans()}
    dropped = spans[EnsembleAdapter.ATS.value]
    assert dropped.status.status_code is StatusCode.ERROR  # kept, though the SDK set OK first
    assert dropped.status.description == f"NodeDropped('{TIMEOUT_REASON}')"
    assert "ats_gate" not in spans  # no gate ran for the dropped adapter
    for adapter in (EnsembleAdapter.RECRUITER, EnsembleAdapter.BALANCED):
        assert spans[adapter.value].status.status_code is StatusCode.OK
        assert spans[adapter.role.value].status.status_code is StatusCode.OK
        assert spans[f"{adapter.value}_gate"].status.status_code is StatusCode.OK
    assert spans["ensemble"].status.status_code is not StatusCode.ERROR  # the chain held it
