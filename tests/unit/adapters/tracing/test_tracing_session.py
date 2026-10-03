"""Story 4.8: every gateway call is one ``llm`` span; off constructs nothing (the I/O matrix)."""

import base64
import json
import sys
from collections.abc import Sequence
from typing import Any

import langsmith
import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import BaseModel, SecretStr

from propulse.adapters.llm.gateway import Gateway, ProviderClient, input_hash
from propulse.adapters.tracing import (
    MISCONFIGURED_EVENT,
    START_FAILED_EVENT,
    Tracing,
    configure,
)
from propulse.adapters.tracing import otel as otel_module
from propulse.adapters.tracing.otel import (
    EXPORT_FAILED_EVENT,
    EXPORT_FAILURES_EVENT,
    SDK_SWITCHES,
    STARTED_EVENT,
    basic_authorization,
    traces_endpoint,
)
from propulse.adapters.tracing.traced_gateway import TracedGateway, record_call
from propulse.config.models import load_model_config
from propulse.config.pricing import load_pricing
from propulse.config.settings import Settings
from propulse.domain.cost import TokenUsage
from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole, Provider
from propulse.domain.llm_calls import LlmCallRecord
from propulse.ports.errors import LlmSchemaViolation, LlmUnavailable
from tests.fixtures.cv.fakes import Clock, RecordingSink
from tests.unit.adapters.llm.support import (
    MESSAGES,
    SECRET_OUTPUT,
    SECRET_PROMPT,
    VALID,
    InMemoryLedger,
    ScriptedProvider,
    Verdict,
)
from tests.unit.adapters.tracing.conftest import (
    PUBLIC_KEY,
    SECRET_KEY,
    TRACES_URL,
    StartTracing,
    traced_settings,
)

RUN_KEY = "0123456789abcdef"
USAGE = TokenUsage(input_tokens=120, output_tokens=30, cache_read_tokens=8)
META = "langsmith.metadata."


def _gateway(tracing: Tracing, *replies: str | Exception) -> tuple[Gateway, ScriptedProvider]:
    local = ScriptedProvider(*replies, usage=USAGE)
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
    return gateway, local


def _spans(tracing: Tracing, exporter: InMemorySpanExporter) -> list[ReadableSpan]:
    tracing.flush()
    return list(exporter.get_finished_spans())


def _text(span: ReadableSpan) -> str:
    return json.dumps({key: str(value) for key, value in (span.attributes or {}).items()})


# --------------------------------------------------------------------------- off


def test_off_returns_none_and_imports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "langsmith",
        "opentelemetry",
        "propulse.adapters.tracing.otel",
        "propulse.adapters.tracing.traced_gateway",
    ):
        monkeypatch.setitem(sys.modules, name, None)  # importing any of them now fails
    environ: dict[str, str] = {}

    assert configure(Settings(), environ=environ) is None
    assert environ == {}


def test_the_app_imports_neither_sdk_while_tracing_is_off() -> None:
    import subprocess  # noqa: PLC0415 - a fresh interpreter, so sys.modules starts empty

    probe = (
        "import sys, propulse.main, propulse.composition, propulse.adapters.tracing\n"
        "loaded = sorted(m for m in sys.modules if m.split('.')[0] in "
        "('langsmith', 'opentelemetry'))\n"
        "print(loaded)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=120
    )

    assert done.stdout.strip() == "[]"


# --------------------------------------------------------------------------- keys missing


@pytest.mark.parametrize(
    ("public", "secret", "missing"),
    [
        (None, None, ["PROPULSE_LANGFUSE_PUBLIC_KEY", "PROPULSE_LANGFUSE_SECRET_KEY"]),
        (PUBLIC_KEY, "  ", ["PROPULSE_LANGFUSE_SECRET_KEY"]),
    ],
)
def test_the_url_without_both_keys_stays_off_with_one_warning(
    sink: RecordingSink,
    monkeypatch: pytest.MonkeyPatch,
    public: str | None,
    secret: str | None,
    missing: list[str],
) -> None:
    monkeypatch.setitem(sys.modules, "propulse.adapters.tracing.otel", None)
    settings = Settings(
        traces_url=TRACES_URL,
        langfuse_public_key=None if public is None else SecretStr(public),
        langfuse_secret_key=None if secret is None else SecretStr(secret),
    )

    assert configure(settings, environ={}) is None

    [entry] = sink.by_event(MISCONFIGURED_EVENT)
    assert entry.level == "warning"
    assert entry.payload is not None
    assert list(entry.payload["missing"]) == missing
    assert "companion key set langfuse" in str(entry.payload["remedy"])
    assert sink.events() == [MISCONFIGURED_EVENT]


# --------------------------------------------------------------------------- on


def test_on_switches_the_sdk_to_otel_only_without_a_langsmith_key(
    start_tracing: StartTracing, sink: RecordingSink
) -> None:
    environ = {"LANGSMITH_API_KEY": "lsv2-should-go", "LANGCHAIN_API_KEY": "old", "KEEP": "1"}

    tracing = start_tracing(environ=environ)

    assert environ == {**SDK_SWITCHES, "LANGSMITH_ENDPOINT": TRACES_URL, "KEEP": "1"}
    assert tracing.destination_hosts() == {"host.docker.internal"}
    assert tracing.collector == "host.docker.internal"
    [started] = sink.by_event(STARTED_EVENT)
    assert started.payload == {"collector_host": "host.docker.internal", "content": False}
    assert PUBLIC_KEY not in sink.dumps() and SECRET_KEY not in sink.dumps()


def test_the_otlp_exporter_posts_to_v1_traces_with_basic_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: list[dict[str, Any]] = []

    class RecordingExporter(InMemorySpanExporter):
        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - the exporter's own kwargs
            built.append(kwargs)
            super().__init__()

    monkeypatch.setattr(otel_module, "OTLPSpanExporter", RecordingExporter)
    tracing = configure(traced_settings(url=TRACES_URL + "/"), environ={})
    assert tracing is not None
    try:
        expected = base64.b64encode(f"{PUBLIC_KEY}:{SECRET_KEY}".encode()).decode()
        [kwargs] = built
        assert kwargs["endpoint"] == f"{TRACES_URL}/v1/traces"
        assert kwargs["headers"] == {"Authorization": f"Basic {expected}"}
        assert traces_endpoint(TRACES_URL + "/") == f"{TRACES_URL}/v1/traces"
        assert basic_authorization("a", "b") == "Basic " + base64.b64encode(b"a:b").decode()
        assert otel_module.OtelTracing is type(tracing)
        assert tracing.client.api_url == TRACES_URL  # type: ignore[attr-defined]
        assert tracing.client.tracing_mode == "otel"  # type: ignore[attr-defined]
        assert not tracing.client.api_key  # type: ignore[attr-defined]
    finally:
        tracing.shutdown()


def test_one_llm_span_per_call_with_metadata_and_no_text(
    start_tracing: StartTracing, exporter: InMemorySpanExporter
) -> None:
    tracing = start_tracing()
    gateway, _ = _gateway(tracing, VALID)
    traced = tracing.wrap(gateway)

    result = traced.complete(LlmRole.SCORER, MESSAGES, Verdict, 30, run_key=RUN_KEY)

    assert result == Verdict(score=91, rationale=SECRET_OUTPUT)
    [span] = _spans(tracing, exporter)
    attributes = dict(span.attributes or {})
    assert span.name == "SCORER"
    assert span.status.status_code is StatusCode.OK
    assert attributes["langsmith.span.kind"] == "llm"
    assert attributes[META + "role"] == "SCORER"
    assert attributes[META + "provider"] == "lmstudio"
    assert attributes[META + "model"] == load_model_config().rows["SCORER"].model
    assert attributes[META + "uncached_input_tokens"] == 120
    assert attributes[META + "output_tokens"] == 30
    assert attributes[META + "cache_read_tokens"] == 8
    assert attributes[META + "cache_hit"] is True
    assert attributes[META + "cost_micro_eur"] == 0
    assert attributes[META + "attempts"] == 1
    assert attributes[META + "fallback_used"] is False
    assert attributes[META + "status"] == "ok"
    assert attributes[META + "run_key"] == RUN_KEY
    assert attributes[META + "input_hash"] == input_hash(MESSAGES, Verdict)
    assert attributes[META + "output_hash"] == short_hash(result.model_dump_json())
    assert isinstance(attributes[META + "latency_ms"], int)
    assert attributes["gen_ai.usage.input_tokens"] == 128
    assert attributes["gen_ai.usage.output_tokens"] == 30
    text = _text(span)
    assert SECRET_PROMPT not in text and SECRET_OUTPUT not in text
    assert "You score job offers" not in text
    assert PUBLIC_KEY not in text and SECRET_KEY not in text


def test_with_the_content_flag_spans_carry_the_messages_and_the_output(
    start_tracing: StartTracing, exporter: InMemorySpanExporter
) -> None:
    tracing = start_tracing(content=True)
    gateway, _ = _gateway(tracing, VALID)

    tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, 30)

    [span] = _spans(tracing, exporter)
    text = _text(span)
    assert SECRET_PROMPT in text and SECRET_OUTPUT in text
    assert PUBLIC_KEY not in text and SECRET_KEY not in text


def test_a_failing_call_raises_as_before_and_its_span_has_the_error_status(
    start_tracing: StartTracing, exporter: InMemorySpanExporter
) -> None:
    tracing = start_tracing()
    failure = LlmUnavailable("model qwen is not loaded", transient=False)
    gateway, local = _gateway(tracing, failure)

    with pytest.raises(LlmUnavailable) as raised:
        tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, 30)

    assert raised.value is failure
    assert len(local.calls) == 1  # the gateway was called once, not twice
    [span] = _spans(tracing, exporter)
    attributes = dict(span.attributes or {})
    assert span.status.status_code is StatusCode.ERROR
    assert attributes[META + "status"] == "unavailable"
    assert attributes[META + "error_type"] == "LlmUnavailable"
    assert META + "output_hash" not in attributes
    assert "not loaded" not in json.dumps([event.attributes for event in span.events], default=str)


def test_a_retried_schema_violation_is_still_one_span(
    start_tracing: StartTracing, exporter: InMemorySpanExporter
) -> None:
    tracing = start_tracing()
    attempts = 1 + load_model_config().rows["SCORER"].max_retries
    gateway, local = _gateway(tracing, *(["{}"] * attempts))

    with pytest.raises(LlmSchemaViolation):
        tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, 30)

    [span] = _spans(tracing, exporter)
    attributes = dict(span.attributes or {})
    assert attributes[META + "attempts"] == len(local.calls) == attempts > 1
    assert attributes[META + "uncached_input_tokens"] == 120 * attempts  # summed over every request


def test_a_call_refused_before_the_gateway_records_is_still_traced(
    start_tracing: StartTracing, exporter: InMemorySpanExporter
) -> None:
    tracing = start_tracing()
    gateway, _ = _gateway(tracing)

    with pytest.raises(ValueError, match="timeout_s"):
        tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, -1)

    [span] = _spans(tracing, exporter)
    attributes = dict(span.attributes or {})
    assert span.status.status_code is StatusCode.ERROR
    assert attributes[META + "error_type"] == "ValueError"
    assert attributes[META + "status"] == "no_record"


def test_a_call_inside_an_active_run_is_its_child(
    start_tracing: StartTracing, exporter: InMemorySpanExporter
) -> None:
    tracing = start_tracing()
    gateway, _ = _gateway(tracing, VALID)
    traced = tracing.wrap(gateway)

    @langsmith.traceable(name="ensemble")
    def graph() -> Verdict:
        return traced.complete(LlmRole.JUDGE, MESSAGES, Verdict, 30)

    graph()

    spans = {span.name: span for span in _spans(tracing, exporter)}
    child, parent = spans["JUDGE"], spans["ensemble"]
    assert child.parent is not None
    assert child.parent.span_id == parent.context.span_id
    assert child.context.trace_id == parent.context.trace_id


# --------------------------------------------------------------------------- failures


class _DownExporter(SpanExporter):
    """A collector that is down: every export raises."""

    def __init__(self) -> None:
        self.attempts = 0

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.attempts += 1
        raise ConnectionRefusedError("collector down at 10.0.0.1")


class _RefusingExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return SpanExportResult.FAILURE


def test_a_collector_down_never_reaches_the_stage_and_is_reported_once(
    sink: RecordingSink,
) -> None:
    down = _DownExporter()
    tracing = configure(traced_settings(), environ={}, span_exporter=down)
    assert tracing is not None
    gateway, _ = _gateway(tracing, VALID, VALID, VALID)
    traced = tracing.wrap(gateway)
    for _ in range(3):
        assert traced.complete(LlmRole.SCORER, MESSAGES, Verdict, 30).score == 91
        tracing.flush()

    tracing.shutdown()

    assert down.attempts >= 2
    [first] = sink.by_event(EXPORT_FAILED_EVENT)
    assert first.level == "warning"
    assert first.payload == {"error_type": "ConnectionRefusedError"}
    [total] = sink.by_event(EXPORT_FAILURES_EVENT)
    assert total.payload is not None and total.payload["failed_count"] == down.attempts
    assert "10.0.0.1" not in sink.dumps()


def test_an_exporter_answering_failure_is_counted_too(sink: RecordingSink) -> None:
    tracing = configure(traced_settings(), environ={}, span_exporter=_RefusingExporter())
    assert tracing is not None
    gateway, _ = _gateway(tracing, VALID)
    tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, 30)

    tracing.shutdown()

    [first] = sink.by_event(EXPORT_FAILED_EVENT)
    assert first.payload == {"error_type": otel_module.EXPORT_REFUSED}
    assert sink.by_event(EXPORT_FAILURES_EVENT)


def test_a_clean_shutdown_emits_no_failure_count(
    start_tracing: StartTracing, sink: RecordingSink
) -> None:
    tracing = start_tracing()
    gateway, _ = _gateway(tracing, VALID)
    tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, 30)

    tracing.shutdown()

    assert not sink.by_event(EXPORT_FAILURES_EVENT)
    assert not sink.by_event(EXPORT_FAILED_EVENT)


class _ExplodingClient:
    """Stands in for a LangSmith client whose tracing fails."""


def test_tracing_that_fails_around_the_call_still_calls_the_gateway_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failures: list[BaseException] = []

    class Inner:
        calls = 0

        def complete(self, *args: object, **kwargs: object) -> BaseModel:
            Inner.calls += 1
            return Verdict(score=1, rationale="r")

    traced = TracedGateway(
        Inner(),  # type: ignore[arg-type]
        langsmith.Client(api_url=TRACES_URL, api_key=None, tracing_mode="otel", info={}),
        content=False,
        on_failure=failures.append,
    )

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("tracing broke")

    monkeypatch.setattr(traced, "_traced", broken)
    assert traced.complete(LlmRole.SCORER, MESSAGES, Verdict, 30) == Verdict(score=1, rationale="r")
    assert Inner.calls == 1
    assert [type(error) for error in failures] == [RuntimeError]


def test_tracing_that_fails_after_the_call_keeps_its_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failures: list[BaseException] = []

    class Inner:
        calls = 0

        def complete(self, *args: object, **kwargs: object) -> BaseModel:
            Inner.calls += 1
            return Verdict(score=2, rationale="r")

    traced = TracedGateway(
        Inner(),  # type: ignore[arg-type]
        langsmith.Client(api_url=TRACES_URL, api_key=None, tracing_mode="otel", info={}),
        content=False,
        on_failure=failures.append,
    )
    real = traced._traced

    def fails_after(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401 - traceable's own
        real(*args, **kwargs)
        raise RuntimeError("export bookkeeping broke")

    monkeypatch.setattr(traced, "_traced", fails_after)
    assert traced.complete(LlmRole.SCORER, MESSAGES, Verdict, 30).score == 2
    assert Inner.calls == 1
    assert len(failures) == 1


def test_annotation_failures_are_reported_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    failures: list[BaseException] = []

    class Inner:
        def complete(self, *args: object, **kwargs: object) -> BaseModel:
            return Verdict(score=3, rationale="r")

    traced = TracedGateway(
        Inner(),  # type: ignore[arg-type]
        langsmith.Client(api_url=TRACES_URL, api_key=None, tracing_mode="otel", info={}),
        content=False,
        on_failure=failures.append,
    )

    def broken(record: object, error: object) -> None:
        raise KeyError("metadata")

    monkeypatch.setattr(TracedGateway, "_annotate", staticmethod(broken))
    assert traced.complete(LlmRole.SCORER, MESSAGES, Verdict, 30).score == 3
    assert [type(error) for error in failures] == [KeyError]


def test_a_record_outside_a_traced_call_is_ignored() -> None:
    record_call(
        LlmCallRecord(
            role="SCORER",
            status="ok",
            duration_ms=1,
            attempts=1,
            fallback_used=False,
            cost_micro_eur=0,
            input_hash="a" * 16,
        )
    )


def test_the_record_hook_failing_never_changes_the_call() -> None:
    def broken(record: LlmCallRecord) -> None:
        raise RuntimeError("hook broke")

    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: ScriptedProvider(VALID, usage=USAGE),
        Provider.ANTHROPIC: ScriptedProvider(),
    }
    gateway = Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        clock=Clock(),
        on_call=broken,
    )

    assert gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, 30).score == 91


def test_the_gateway_hands_one_record_per_call() -> None:
    records: list[LlmCallRecord] = []
    providers: dict[Provider, ProviderClient] = {
        Provider.LMSTUDIO: ScriptedProvider("{}", VALID, usage=USAGE),
        Provider.ANTHROPIC: ScriptedProvider(),
    }
    gateway = Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=InMemoryLedger(),
        clock=Clock(),
        on_call=records.append,
    )

    result = gateway.complete(LlmRole.SCORER, MESSAGES, Verdict, 30, run_key=RUN_KEY)

    [record] = records
    assert record.ok and record.status == "ok"
    assert record.attempts == 2
    assert record.usage == USAGE.plus(USAGE)
    assert record.cache_hit
    assert record.output_hash == short_hash(result.model_dump_json())
    assert record.input_hash == input_hash(MESSAGES, Verdict)
    assert (record.role, record.provider, record.run_key) == ("SCORER", "lmstudio", RUN_KEY)
    assert record.endpoint_host is None


def test_a_session_that_cannot_start_leaves_the_app_untraced(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("cannot start with sk-lf-sentinel-secret")

    monkeypatch.setattr(otel_module, "start", broken)

    assert configure(traced_settings(), environ={}) is None

    [entry] = sink.by_event(START_FAILED_EVENT)
    assert entry.payload == {"error_type": "OSError"}
    assert SECRET_KEY not in sink.dumps()


# --------------------------------------------------------------------------- review fixes


@pytest.mark.parametrize(
    "url",
    [
        "http://langfuse.example.com:3000/api/public/otel",
        "https://cloud.langfuse.com/api/public/otel",
        "http://10.0.0.5:3000/api/public/otel",
    ],
)
def test_a_collector_off_this_machine_leaves_tracing_off_with_one_warning(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setitem(sys.modules, "propulse.adapters.tracing.otel", None)

    assert configure(traced_settings(url=url), environ={}) is None

    [entry] = sink.by_event(MISCONFIGURED_EVENT)
    assert entry.payload is not None
    assert "not on this machine" in str(entry.payload["reason"])
    assert "host.docker.internal" in str(entry.payload["remedy"])
    assert sink.events() == [MISCONFIGURED_EVENT]


@pytest.mark.parametrize(
    "url", ["http://localhost:3000/otel", "http://127.0.0.1:3000/otel", "http://[::1]:3000/otel"]
)
def test_a_collector_on_this_machine_is_accepted(
    exporter: InMemorySpanExporter, sink: RecordingSink, url: str
) -> None:
    tracing = configure(traced_settings(url=url), environ={}, span_exporter=exporter)
    assert tracing is not None
    tracing.shutdown()

    assert not sink.by_event(MISCONFIGURED_EVENT)


def test_the_real_environment_is_switched_while_on_and_restored_after(
    exporter: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os  # noqa: PLC0415 - the process environment itself is under test

    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2-hosted-key")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://api.smith.langchain.com")
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)

    tracing = configure(traced_settings(), span_exporter=exporter)
    assert tracing is not None
    try:
        assert "LANGSMITH_API_KEY" not in os.environ
        assert os.environ["LANGSMITH_ENDPOINT"] == TRACES_URL
        assert os.environ["LANGSMITH_TRACING"] == "true"
        assert not tracing.client.api_key  # type: ignore[attr-defined]
        assert langsmith.Client().api_url == TRACES_URL  # a default client targets the collector
    finally:
        tracing.shutdown()

    assert os.environ["LANGSMITH_API_KEY"] == "lsv2-hosted-key"
    assert os.environ["LANGSMITH_ENDPOINT"] == "https://api.smith.langchain.com"
    assert "LANGSMITH_TRACING" not in os.environ


def test_a_start_that_fails_part_way_cleans_up_and_restores_the_environment(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    shut: list[bool] = []
    real_provider = otel_module.TracerProvider

    class TrackedProvider(real_provider):  # type: ignore[misc, valid-type]
        def shutdown(self) -> None:
            shut.append(True)
            super().shutdown()

    def broken_client(**kwargs: object) -> None:
        raise RuntimeError("client broke")

    monkeypatch.setattr(otel_module, "TracerProvider", TrackedProvider)
    monkeypatch.setattr(otel_module, "Client", broken_client)
    environ = {"LANGSMITH_API_KEY": "kept", "KEEP": "1"}

    assert (
        configure(traced_settings(), environ=environ, span_exporter=InMemorySpanExporter()) is None
    )

    assert environ == {"LANGSMITH_API_KEY": "kept", "KEEP": "1"}
    assert shut == [True]
    [entry] = sink.by_event(START_FAILED_EVENT)
    assert entry.payload == {"error_type": "RuntimeError"}


class _HangingExporter(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        import time  # noqa: PLC0415

        time.sleep(30)
        return SpanExportResult.SUCCESS


def test_shutdown_keeps_to_its_budget_when_the_collector_hangs(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time  # noqa: PLC0415

    monkeypatch.setattr(otel_module, "SHUTDOWN_BUDGET_S", 0.5)
    tracing = configure(traced_settings(), environ={}, span_exporter=_HangingExporter())
    assert tracing is not None
    gateway, _ = _gateway(tracing, VALID)
    tracing.wrap(gateway).complete(LlmRole.SCORER, MESSAGES, Verdict, 30)

    began = time.monotonic()
    tracing.shutdown()

    assert time.monotonic() - began < 2.0
    [total] = sink.by_event(EXPORT_FAILURES_EVENT)
    assert total.payload is not None and total.payload["failed_count"] >= 1


def test_a_flush_that_does_not_finish_counts_as_a_failure(
    start_tracing: StartTracing, sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracing = start_tracing()
    monkeypatch.setattr(tracing._provider, "force_flush", lambda timeout_millis: False)  # type: ignore[attr-defined]

    tracing.flush()

    [first] = sink.by_event(EXPORT_FAILED_EVENT)
    assert first.payload == {"error_type": otel_module.FLUSH_INCOMPLETE}


def test_the_collector_label_says_when_prompts_and_outputs_are_traced(
    start_tracing: StartTracing,
) -> None:
    assert start_tracing(content=True).collector == (
        "host.docker.internal, with prompts and outputs"
    )


def test_a_missing_record_without_an_error_is_not_labelled_a_failure() -> None:
    from propulse.adapters.tracing.traced_gateway import _metadata  # noqa: PLC0415

    assert _metadata(None, None) == {"status": "no_record"}
    assert _metadata(None, ValueError("x")) == {"status": "no_record", "error_type": "ValueError"}
