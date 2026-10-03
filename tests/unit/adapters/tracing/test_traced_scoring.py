"""Story 4.8 acceptance: a scoring run through the real gateway is one ``llm`` span, no text."""

import json

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from propulse.adapters.llm.gateway import Gateway, ProviderClient
from propulse.config.models import load_model_config
from propulse.config.pricing import load_pricing
from propulse.domain.cost import TokenUsage
from propulse.domain.llm import Provider
from propulse.pipeline.stages.score import ScoreStage
from tests.fixtures.cv.fakes import Clock, MemoryInputs, RecordingSink
from tests.fixtures.scoring import (
    CRITERIA,
    MemoryCriteria,
    MemoryLedger,
    MemoryScores,
    cv_version,
    offer,
    output,
)
from tests.unit.adapters.llm.support import InMemoryLedger, ScriptedProvider
from tests.unit.adapters.tracing.conftest import PUBLIC_KEY, SECRET_KEY, StartTracing

META = "langsmith.metadata."
RATIONALE = "PROPULSE-RATIONALE: fits the RAG platform work."
DESCRIPTION = "PROPULSE-OFFER: we build RAG platforms for the Paris office."


def test_a_scoring_run_exports_one_llm_span_per_model_call_without_text(
    start_tracing: StartTracing, exporter: InMemorySpanExporter, sink: RecordingSink
) -> None:
    tracing = start_tracing()
    reply = output(score=91, rationale=RATIONALE).model_dump_json()
    local = ScriptedProvider(
        reply, reply, usage=TokenUsage(input_tokens=900, output_tokens=120), clock=None
    )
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
    inputs = MemoryInputs()
    inputs.versions = [cv_version()]
    stage = ScoreStage(
        tracing.wrap(gateway),
        criteria=MemoryCriteria(CRITERIA),
        inputs=inputs,
        scores=MemoryScores(),
        ledger=MemoryLedger(),
        call_budget_s=540.0,
        chain_version="c" * 16,
    )

    first = stage.run(offer(1, description=DESCRIPTION))
    second = stage.run(offer(2, description=DESCRIPTION))
    tracing.flush()

    assert first.status == second.status == "ok"
    spans = list(exporter.get_finished_spans())
    assert len(spans) == len(local.calls) == 2  # exactly one span per model call
    gateway_entries = sink.by_event("gateway.completed")
    for span, result, entry in zip(spans, (first, second), gateway_entries, strict=True):
        attributes = dict(span.attributes or {})
        assert span.name == "SCORER"
        assert attributes["langsmith.span.kind"] == "llm"
        assert attributes[META + "role"] == "SCORER"
        assert attributes[META + "model"] == load_model_config().rows["SCORER"].model
        assert attributes[META + "uncached_input_tokens"] == 900
        assert attributes[META + "output_tokens"] == 120
        assert attributes[META + "cost_micro_eur"] == 0
        assert attributes[META + "run_key"] == result.run_key
        assert attributes[META + "input_hash"] == entry.input_hash  # the audit entry's hashes
        assert attributes[META + "output_hash"] == entry.output_hash
        text = json.dumps({key: str(value) for key, value in attributes.items()})
        assert RATIONALE not in text and DESCRIPTION not in text
        assert "PROPULSE-" not in text
        assert PUBLIC_KEY not in text and SECRET_KEY not in text
