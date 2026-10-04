"""Stories 4.1 and 4.9 with tracing on: the graph run holds the node runs, each its llm span.

A dropped node's run ends in error, naming its reason (story 4.9).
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
from propulse.domain.adaptation import AdaptInputs
from propulse.domain.cost import TokenUsage
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import TIMEOUT_REASON, EnsembleAdapter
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


class HangingProvider(ScriptedProvider):
    """The persona's adapted CV for every role; the ATS role's call hangs past its node timeout."""

    def __init__(self, hang_s: float) -> None:
        super().__init__()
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
        if row.name == LlmRole.ENSEMBLE_ATS.value:
            time.sleep(self.hang_s)
        on_usage(TokenUsage(input_tokens=10, output_tokens=5))
        return adapted_document().model_dump_json()


def test_a_dropped_node_ends_in_error_naming_its_reason(
    start_tracing: StartTracing, exporter: InMemorySpanExporter, sink: RecordingSink
) -> None:
    tracing = start_tracing()
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: HangingProvider(hang_s=0.6),
        Provider.ANTHROPIC: ScriptedProvider(),
    }
    gateway = Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        on_call=tracing.record,
    )
    ensemble = Ensemble(
        GatewaySource(tracing.wrap(gateway)),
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
    for adapter in (EnsembleAdapter.RECRUITER, EnsembleAdapter.BALANCED):
        assert spans[adapter.value].status.status_code is StatusCode.OK
        assert spans[adapter.role.value].status.status_code is StatusCode.OK
    assert spans["ensemble"].status.status_code is StatusCode.ERROR  # LangGraph re-raised
