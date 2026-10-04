"""Story 4.9: the trace check, on a recorded Langfuse answer, and the demo's scripted build.

No network: the check reads ``tests/fixtures/langfuse/ensemble_trace.json``, the observations
the user's Langfuse returned for a demo run with the content flag off (trace
``a48149740f5a2cbc3dc2aae23ebd0f44``, story 4.3: the ``judge`` run and its ``JUDGE`` span
included), trimmed to the fields the check reads; and the demo runs untraced.
"""

import copy
import importlib.util
import io
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanContext

from propulse.domain.ensemble import TIMEOUT_REASON, EnsembleAdapter
from tests.fixtures.adaptation import ADAPTED_MARKER

ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = ROOT / "scripts" / "demo_ensemble_trace.py"
RECORDED = ROOT / "tests" / "fixtures" / "langfuse" / "ensemble_trace.json"
KEYS = ("pk-lf-sentinel-public", "sk-lf-sentinel-secret")
FAST = {"step_s": 0.05, "hang_s": 0.6, "budget_s": 0.2, "margin_s": 0.1}


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("demo_ensemble_trace", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SCRIPT = _script()


def _recorded() -> dict[str, Any]:
    trace: dict[str, Any] = json.loads(RECORDED.read_text(encoding="utf-8"))
    return trace


def _named(trace: dict[str, Any], name: str) -> dict[str, Any]:
    [found] = [item for item in trace["observations"] if item["name"] == name]
    return found


def _verdicts(trace: dict[str, Any], *, content: bool = False) -> dict[str, bool]:
    return {row.name: row.passed for row in SCRIPT.check_trace(trace, content=content)}


def _failed(trace: dict[str, Any]) -> list[str]:
    return [name for name, passed in _verdicts(trace).items() if not passed]


def test_the_recorded_trace_passes_every_check() -> None:
    rows = SCRIPT.check_trace(_recorded())

    assert [row.passed for row in rows] == [True] * 10
    table = SCRIPT.render(rows)
    assert table.endswith("verdict: PASS")
    assert "NodeDropped('timeout')" in table


def test_no_root_fails_every_structural_check() -> None:
    trace = _recorded()
    _named(trace, "ensemble")["name"] = "LangGraph"

    assert _failed(trace) == [
        "one ensemble root",
        "three adapter runs under it",
        "they ran at overlapping times",
        "each holds its llm span",
        "ats dropped, in error",
        "__error_handler__ats under the root",
        "each kept adapter's gate holds its CLAIM_EXTRACTOR span",
        "the judge run under the root holds its JUDGE span",
    ]


def test_nodes_one_after_another_do_not_overlap() -> None:
    trace = _recorded()
    _named(trace, "balanced")["startTime"] = "2026-10-03T17:34:30.000Z"

    assert _failed(trace) == ["they ran at overlapping times"]


def test_a_missing_timing_fails_the_overlap() -> None:
    trace = _recorded()
    _named(trace, "recruiter")["endTime"] = None

    assert _failed(trace) == ["they ran at overlapping times"]


def test_an_llm_span_outside_its_node_is_caught() -> None:
    trace = _recorded()
    _named(trace, "ENSEMBLE_RECRUITER")["parentObservationId"] = _named(trace, "ensemble")["id"]

    assert _failed(trace) == ["each holds its llm span"]


def test_a_dropped_node_not_in_error_or_not_named_is_caught() -> None:
    quiet = _recorded()
    _named(quiet, "ats")["level"] = "DEFAULT"
    unnamed = _recorded()
    _named(unnamed, "ats")["statusMessage"] = "CancelledError()"

    assert _failed(quiet) == ["ats dropped, in error"]
    assert _failed(unnamed) == ["ats dropped, in error"]


def test_another_adapter_in_error_is_caught() -> None:
    trace = _recorded()
    _named(trace, "balanced")["level"] = "ERROR"

    [row] = [row for row in SCRIPT.check_trace(trace) if row.name == "ats dropped, in error"]
    assert not row.passed and "another adapter" in row.detail


def test_a_missing_dropped_node_is_caught() -> None:
    trace = _recorded()
    trace["observations"] = [item for item in trace["observations"] if item["name"] != "ats"]

    assert "ats dropped, in error" in _failed(trace)


def test_cv_text_in_any_observation_fails_unless_content_was_on() -> None:
    trace = _recorded()
    _named(trace, "ENSEMBLE_BALANCED")["output"] = json.dumps({"summary": [ADAPTED_MARKER]})

    assert _failed(trace) == ["no CV or Offer text"]
    assert all(_verdicts(trace, content=True).values())
    assert SCRIPT.render(SCRIPT.check_trace(trace)).endswith("verdict: FAIL")


def test_a_trace_without_observations_fails() -> None:
    assert _failed({"id": "x"}) == _failed({"id": "x", "observations": []})
    assert "one ensemble root" in _failed({"id": "x"})


def test_the_demo_drops_the_ats_node_and_keeps_the_others_untraced() -> None:
    timings = SCRIPT.Timings(**FAST)
    ensemble = SCRIPT.build_ensemble(SCRIPT.build_gateway(timings), timings)

    run = ensemble.run(SCRIPT.demo_offer())

    kept = [EnsembleAdapter.RECRUITER, EnsembleAdapter.BALANCED]
    assert [item.adapter for item in run.candidates] == kept
    assert [item.adapter for item in run.survivors] == kept  # both passed their gates
    assert [(item.adapter, item.reason) for item in run.dropped] == [
        (EnsembleAdapter.ATS, TIMEOUT_REASON)
    ]
    assert run.winner is EnsembleAdapter.RECRUITER  # the scripted Judge's pick
    described = SCRIPT.describe_run(run)
    assert "ats        dropped    timeout" in described
    assert "recruiter  kept" in described and "scores 71/79/75" in described
    assert "  winner: recruiter" in described and described.endswith("status: ok")


def test_the_scripted_model_sends_nothing_anywhere_else() -> None:
    timings = SCRIPT.Timings(**FAST)
    assert SCRIPT.ScriptedModel(timings).enabled
    assert not SCRIPT.NoProvider(timings).enabled
    ledger = SCRIPT.NoLedger()
    assert (ledger.month_to_date("2026-10"), ledger.breakdown("2026-10")) == (0, ())


def test_the_collector_is_read_from_the_host_and_must_be_local() -> None:
    container = {"PROPULSE_TRACES_URL": "http://host.docker.internal:3000/api/public/otel/"}

    assert SCRIPT.traces_url(container) == "http://localhost:3000/api/public/otel"
    assert SCRIPT.traces_url({}) == SCRIPT.DEFAULT_TRACES_URL
    assert SCRIPT.host_side("http://host.docker.internal/x") == "http://localhost/x"
    assert SCRIPT.api_base("http://127.0.0.1:3000/api/public/otel") == "http://127.0.0.1:3000"
    with pytest.raises(ValueError, match="this machine"):
        SCRIPT.api_base("https://cloud.langfuse.com/api/public/otel")
    with pytest.raises(ValueError):
        SCRIPT.api_base("http://localhost:notaport/api/public/otel")


@pytest.mark.parametrize(
    "url",
    ["https://cloud.langfuse.com/api/public/otel", "http://localhost:x/otel", "ftp://localhost"],
)
def test_an_unusable_collector_exits_with_a_remedy(url: str) -> None:
    with pytest.raises(SystemExit, match="Remedy: set it to a collector on this machine"):
        SCRIPT.main(["--check", "t"], environ={"PROPULSE_TRACES_URL": url})


def _span(name: str, *, parent: SpanContext | None) -> ReadableSpan:
    context = SpanContext(trace_id=0xABC, span_id=0x1, is_remote=False)
    return ReadableSpan(name=name, context=context, parent=parent)


def test_the_trace_id_of_the_graph_run_is_kept_and_every_span_exported() -> None:
    inner = InMemorySpanExporter()
    recorder = SCRIPT.TraceIds(inner)
    child_of = SpanContext(trace_id=0xABC, span_id=0x2, is_remote=False)

    result = recorder.export([_span("ats", parent=child_of), _span("ensemble", parent=None)])

    assert result is SpanExportResult.SUCCESS
    assert recorder.trace_ids == [format(0xABC, "032x")]
    assert len(inner.get_finished_spans()) == 2
    assert recorder.force_flush()
    recorder.shutdown()


type Get = Callable[[urllib.request.Request], dict[str, Any]]


def _pages(*answers: dict[str, Any] | Exception) -> tuple[Get, list[urllib.request.Request]]:
    seen: list[urllib.request.Request] = []
    queue = list(answers)

    def get(request: urllib.request.Request) -> dict[str, Any]:
        seen.append(request)
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return get, seen


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://localhost", code, "x", Message(), io.BytesIO())


def test_fetch_reads_every_page_with_basic_auth_until_the_trace_is_whole() -> None:
    observations = _recorded()["observations"]
    get, seen = _pages(
        {"data": observations[:2], "meta": {}},
        {"data": observations[:5], "meta": {"cursor": "next"}},
        {"data": observations[5:], "meta": {}},
    )
    waits: list[float] = []

    trace = SCRIPT.fetch_trace("http://localhost:3000", "t1", KEYS, sleep=waits.append, get=get)

    assert trace == {"id": "t1", "observations": observations}
    assert waits == [SCRIPT.FETCH_WAIT_S]
    query = parse_qs(urlsplit(seen[-1].full_url).query)
    assert query["traceId"] == ["t1"] and query["cursor"] == ["next"]
    assert urlsplit(seen[0].full_url).path == "/api/public/v2/observations"
    assert seen[0].get_header("Authorization", "").startswith("Basic ")


def test_fetch_retries_a_transient_failure_and_stops_on_refused_keys() -> None:
    whole = {"data": _recorded()["observations"], "meta": {}}
    get, _ = _pages(_http(404), urllib.error.URLError("down"), whole)

    assert SCRIPT.fetch_trace("http://localhost:3000", "t", KEYS, sleep=lambda _: None, get=get)
    refused, _ = _pages(_http(401))
    with pytest.raises(SystemExit, match="refused the keys"):
        SCRIPT.fetch_trace("http://localhost:3000", "t", KEYS, sleep=lambda _: None, get=refused)


def test_fetch_gives_up_on_a_trace_that_never_comes_back_whole() -> None:
    get, _ = _pages(*({"data": [], "meta": {}} for _ in range(3)))

    with pytest.raises(
        SystemExit, match="0 observations so far, missing CLAIM_EXTRACTOR, ENSEMBLE_ATS"
    ):
        SCRIPT.fetch_trace(
            "http://localhost:3000", "t", KEYS, attempts=3, sleep=lambda _: None, get=get
        )


def test_check_prints_the_table_and_exits_by_the_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = copy.deepcopy(_recorded())
    _named(broken, "ats")["level"] = "DEFAULT"
    answers = iter([_recorded(), broken])
    monkeypatch.setattr(SCRIPT, "keychain_keys", lambda: KEYS)
    monkeypatch.setattr(SCRIPT, "fetch_trace", lambda base, trace_id, keys: next(answers))

    assert SCRIPT.main(["--check", "t"], environ={}) == 0
    assert SCRIPT.main(["--check", "t"], environ={}) == 1
    out = capsys.readouterr().out
    assert "verdict: PASS" in out and "verdict: FAIL" in out
    assert KEYS[1] not in out


def test_a_gate_after_the_dropped_node_or_no_error_handler_is_caught() -> None:
    gated = _recorded()
    gate = {**_named(gated, "ats"), "id": "gate-after-drop", "name": "ats_gate", "level": ""}
    gated["observations"] = [*gated["observations"], gate]
    unhandled = _recorded()
    _named(unhandled, "__error_handler__ats")["parentObservationId"] = "elsewhere"

    assert _failed(gated) == ["no gate after the dropped ats"]
    assert _failed(unhandled) == ["__error_handler__ats under the root"]


def test_the_recorded_trace_has_the_story_4_2_shape() -> None:
    trace = _recorded()
    parent = {item["id"]: item.get("parentObservationId") for item in trace["observations"]}
    name = {item["id"]: item["name"] for item in trace["observations"]}

    for adapter in ("ats", "recruiter", "balanced"):  # root > chain > graph > node
        node = _named(trace, adapter)["id"]
        assert name[parent[node]] == f"{adapter}_graph"
        assert name[parent[parent[node]]] == f"{adapter}_chain"
        assert name[parent[parent[parent[node]]]] == "ensemble"


def test_a_gate_missing_or_without_its_extractor_span_is_caught() -> None:
    missing = _recorded()
    missing["observations"] = [
        item for item in missing["observations"] if item["name"] != "balanced_gate"
    ]
    moved = _recorded()
    gate = _named(moved, "recruiter_gate")["id"]
    [span] = [
        item
        for item in moved["observations"]
        if item["name"] == "CLAIM_EXTRACTOR" and item["parentObservationId"] == gate
    ]
    span["parentObservationId"] = _named(moved, "ensemble")["id"]

    for trace in (missing, moved):
        assert _failed(trace) == ["each kept adapter's gate holds its CLAIM_EXTRACTOR span"]


def test_an_observation_listed_twice_counts_once() -> None:
    trace = _recorded()
    trace["observations"] = [*trace["observations"], _named(trace, "balanced"), "not an object"]

    assert all(_verdicts(trace).values())


def test_naive_timestamps_are_read_as_utc() -> None:
    trace = _recorded()
    _named(trace, "balanced")["startTime"] = "2026-10-03T15:03:41.957"

    assert all(_verdicts(trace).values())


def test_fetch_waits_for_a_named_observation_that_comes_late() -> None:
    observations = _recorded()["observations"]
    early = [item for item in observations if item["name"] != "__error_handler__ats"]
    get, seen = _pages({"data": early, "meta": {}}, {"data": observations, "meta": {}})

    trace = SCRIPT.fetch_trace("http://localhost:3000", "t", KEYS, sleep=lambda _: None, get=get)

    assert len(seen) == 2 and len(trace["observations"]) == len(observations)


def test_fetch_stops_on_a_repeated_cursor() -> None:
    observations = _recorded()["observations"]
    get, seen = _pages(
        {"data": observations, "meta": {"cursor": "same"}},
        {"data": observations, "meta": {"cursor": "same"}},
    )

    trace = SCRIPT.fetch_trace("http://localhost:3000", "t", KEYS, sleep=lambda _: None, get=get)

    assert len(seen) == 2 and len(trace["observations"]) == len(observations)


def test_fetch_retries_a_bad_body_or_a_dropped_connection() -> None:
    whole = {"data": _recorded()["observations"], "meta": {}}
    get, seen = _pages(ValueError("not JSON"), ConnectionResetError("reset"), whole)

    assert SCRIPT.fetch_trace("http://localhost:3000", "t", KEYS, sleep=lambda _: None, get=get)
    assert len(seen) == 3
    bad, _ = _pages(*(ValueError("not JSON") for _ in range(2)))
    with pytest.raises(SystemExit, match="ValueError"):
        SCRIPT.fetch_trace(
            "http://localhost:3000", "t", KEYS, attempts=2, sleep=lambda _: None, get=bad
        )


class _Body:
    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def __enter__(self) -> io.BytesIO:
        return io.BytesIO(self.raw)

    def __exit__(self, *exc: object) -> None:
        return None


def test_a_body_that_is_not_a_json_object_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    request = urllib.request.Request("http://localhost:3000/x")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Body(b"[1, 2]"))
    with pytest.raises(ValueError, match="not a JSON object"):
        SCRIPT._get(request)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Body(b'{"data": []}'))
    assert SCRIPT._get(request) == {"data": []}


def test_a_judge_missing_or_without_its_judge_span_is_caught() -> None:
    missing = _recorded()
    missing["observations"] = [item for item in missing["observations"] if item["name"] != "judge"]
    moved = _recorded()
    _named(moved, "JUDGE")["parentObservationId"] = _named(moved, "ensemble")["id"]
    nested = _recorded()
    _named(nested, "judge")["parentObservationId"] = _named(nested, "recruiter_chain")["id"]

    for trace in (missing, moved, nested):
        assert _failed(trace) == ["the judge run under the root holds its JUDGE span"]


def test_the_demo_waits_for_the_judge_observations() -> None:
    assert {"judge", "JUDGE"} <= SCRIPT.REQUIRED_NAMES
