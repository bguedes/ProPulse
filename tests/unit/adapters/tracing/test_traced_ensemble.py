"""Story 4.1 with tracing on: one graph run holds the three node runs, each holding its llm span."""

import json

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from propulse.adapters.llm.gateway import Gateway, ProviderClient
from propulse.config.models import load_model_config
from propulse.config.pricing import load_pricing
from propulse.domain.adaptation import AdaptInputs
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.domain.offers import Offer
from propulse.ensemble import Ensemble
from propulse.pipeline.stages.adapt_gate import generate_candidate
from propulse.ports.llm import LLMGateway
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import Clock, RecordingSink
from tests.fixtures.ensemble import CHAINS, budgets, inputs_for
from tests.fixtures.scoring import offer
from tests.unit.adapters.llm.support import InMemoryLedger, ScriptedProvider
from tests.unit.adapters.tracing.conftest import StartTracing

DESCRIPTION = "PROPULSE-OFFER-4-1: we build RAG platforms for the Paris office."


class GatewaySource:
    """The adaptation stage's two seams, over a real (traced) gateway."""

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


def _parent(span: ReadableSpan) -> int | None:
    return None if span.parent is None else span.parent.span_id


def test_the_graph_run_holds_three_node_runs_each_holding_its_llm_span(
    start_tracing: StartTracing, exporter: InMemorySpanExporter, sink: RecordingSink
) -> None:
    tracing = start_tracing()
    reply = adapted_document().model_dump_json()
    local = ScriptedProvider(reply, reply, reply, clock=None)
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: local,
        Provider.ANTHROPIC: ScriptedProvider(),
    }
    gateway = Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        clock=Clock(),
        on_call=tracing.record,
    )
    ensemble = Ensemble(
        GatewaySource(tracing.wrap(gateway)), budgets=budgets(), chain_versions=CHAINS
    )

    run = ensemble.run(offer(1, description=DESCRIPTION))
    tracing.flush()

    assert len(run.candidates) == 3
    spans = list(exporter.get_finished_spans())
    by_id = {span.context.span_id: span for span in spans if span.context is not None}
    [root] = [span for span in spans if span.name == "ensemble"]
    nodes = {adapter: [s for s in spans if s.name == adapter.value] for adapter in EnsembleAdapter}
    for adapter, found in nodes.items():
        [node] = found
        assert root.context is not None and node.context is not None
        assert _parent(node) == root.context.span_id  # the node run is in the graph run
        [llm] = [s for s in spans if s.name == adapter.role.value]
        assert _parent(llm) == node.context.span_id  # the model call is in its node
        assert dict(llm.attributes or {})["langsmith.span.kind"] == "llm"
    assert _parent(root) is None or _parent(root) not in by_id
    dumped = json.dumps([dict(span.attributes or {}) for span in spans], default=str)
    assert ADAPTED_MARKER not in dumped  # no CV text in any span, the graph's included
    assert "PROPULSE-OFFER-4-1" not in dumped
