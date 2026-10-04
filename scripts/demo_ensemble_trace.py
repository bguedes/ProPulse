"""Show the Ensemble's graph in a trace viewer, then check what the viewer received (story 4.9).

The demo runs the real Ensemble (its LangGraph graph, prompts, gates and the real LLM gateway)
on an anonymised Offer and the synthetic persona's CV. Only the model is scripted: each adapter
role answers the persona's adapted CV after a short pause, the ``ats`` role hangs past its node
timeout, so one node is dropped, and the ``CLAIM_EXTRACTOR`` role answers a faithful extraction,
so the two other candidates pass their gates (story 4.2), and the ``JUDGE`` role scores the
two survivors and picks ``recruiter`` (story 4.3). No model is called and nothing of Bruno's
(CV, Offers) is read.

Tracing is real: the spans go to ``PROPULSE_TRACES_URL`` (a collector on this machine only, as
story 4.8 enforces; ``host.docker.internal`` is read as ``localhost``, since this runs on the
host), authenticated with the Langfuse keys the companion reads from the OS keychain (``uv run
python -m companion key set langfuse``). The demo prints the trace id.

``--check <trace id>`` reads that trace's observations back from Langfuse's public API with
Basic auth and prints a pass/fail table. It reads ``GET /api/public/v2/observations?traceId=``,
the real-time read path of Langfuse v4: a v4 deployment in events-only mode answers 404 on
``GET /api/public/traces/{id}``, and the other read endpoints lag by minutes. It checks:

- one ``ensemble`` root;
- the three adapter runs under it (each inside its chain since story 4.2), started at
  overlapping times, each holding its ``llm`` span;
- the dropped node in error, naming its reason, its error handler under the root, and no gate
  run after it;
- each kept adapter's gate run under the root, holding its ``CLAIM_EXTRACTOR`` span;
- the ``judge`` run directly under the root, holding its ``JUDGE`` span (story 4.3);
- no CV or Offer text in the trace (skipped with ``--content``, for a demo run with
  ``PROPULSE_TRACES_CONTENT=1``, which puts the anonymised prompts and outputs in the spans).

Usage::

    uv run python scripts/demo_ensemble_trace.py
    uv run python scripts/demo_ensemble_trace.py --check <trace id>
"""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, SecretStr

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opentelemetry.sdk.trace import ReadableSpan  # noqa: E402
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult  # noqa: E402

from propulse.adapters.llm.gateway import Gateway, OnCall, ProviderClient  # noqa: E402
from propulse.adapters.tracing import Tracing, configure  # noqa: E402
from propulse.config.models import ModelRow, load_model_config  # noqa: E402
from propulse.config.pricing import load_pricing  # noqa: E402
from propulse.config.settings import Settings  # noqa: E402
from propulse.domain.adaptation import AdaptInputs, GatedAttempt  # noqa: E402
from propulse.domain.brief import is_local_host  # noqa: E402
from propulse.domain.cost import CostEntry, RoleSpend, TokenUsage  # noqa: E402
from propulse.domain.cv import CvDocument  # noqa: E402
from propulse.domain.ensemble import ADAPTER_ROLES, EnsembleAdapter, EnsembleRun  # noqa: E402
from propulse.domain.llm import ChatMessage, LlmRole, Provider  # noqa: E402
from propulse.domain.offers import Offer  # noqa: E402
from propulse.ensemble import Ensemble  # noqa: E402
from propulse.pipeline.stages.adapt_gate import gate_candidate, generate_candidate  # noqa: E402
from propulse.pipeline.stages.adapt_prompts import EXTRACT_PROMPT_PATH, load_prompt  # noqa: E402
from propulse.ports.llm import LLMGateway  # noqa: E402
from tests.fixtures.adaptation import (  # noqa: E402
    ADAPTED_MARKER,
    adapted_document,
    faithful_extractor,
)
from tests.fixtures.cv.persona import EXPERIENCE, HEADER  # noqa: E402
from tests.fixtures.ensemble import (  # noqa: E402
    CHAINS,
    decision_for,
    inputs_for,
    judged_adapters,
)
from tests.fixtures.scoring import offer  # noqa: E402

DEFAULT_TRACES_URL: Final = "http://localhost:3000/api/public/otel"
TRACES_URL_VAR: Final = "PROPULSE_TRACES_URL"
CONTENT_VAR: Final = "PROPULSE_TRACES_CONTENT"
CONTAINER_HOST: Final = "host.docker.internal"
HOST_SIDE: Final = "localhost"
OTEL_PATH: Final = "/api/public/otel"
OBSERVATIONS_PATH: Final = "/api/public/v2/observations"
OBSERVATION_FIELDS: Final = "core,basic,io,metadata"
PAGE_SIZE: Final = 1000
GRAPH_NAME: Final = "ensemble"
DROPPED: Final = EnsembleAdapter.ATS
DROP_REASON: Final = "timeout"
ERROR_LEVEL: Final = "ERROR"
OFFER_MARKER: Final = "DEMO-OFFER-4-9"
DESCRIPTION: Final = (
    f"{OFFER_MARKER}: Example Corp builds retrieval platforms for its Paris office and hires a "
    "solution architect, in English."
)
CV_SENTINELS: Final = (
    ADAPTED_MARKER,
    HEADER[0],
    EXPERIENCE[0][4][0],
    OFFER_MARKER,
)
"""Strings only the persona's CV or the demo Offer hold: none may reach a trace without content."""
ERROR_HANDLER: Final = f"__error_handler__{DROPPED.value}"
"""LangGraph's name for the run of the dropped node's error handler."""
DROPPED_GATE: Final = f"{DROPPED.value}_gate"
"""The dropped adapter's gate node: it never runs (story 4.2)."""
EXTRACTOR: Final = LlmRole.CLAIM_EXTRACTOR.value
JUDGE_NODE: Final = "judge"
"""The Judge's node run (story 4.3): it holds the ``JUDGE`` span."""
JUDGE: Final = LlmRole.JUDGE.value
REQUIRED_NAMES: Final = frozenset(
    {
        GRAPH_NAME,
        ERROR_HANDLER,
        *(adapter.value for adapter in EnsembleAdapter),
        *(adapter.role.value for adapter in EnsembleAdapter),
        *(f"{adapter.value}_gate" for adapter in EnsembleAdapter if adapter is not DROPPED),
        EXTRACTOR,
        JUDGE_NODE,
        JUDGE,
    }
)
"""The observations the check waits for: the root, each node, gate and gateway call, the
handler, the Judge."""
FETCH_ATTEMPTS: Final = 15
FETCH_WAIT_S: Final = 2.0
HTTP_TIMEOUT_S: Final = 10.0
TOKENS: Final = TokenUsage(input_tokens=1200, output_tokens=600)
MS_PER_S: Final = 1000


@dataclass(frozen=True, slots=True)
class Timings:
    """How long the scripted model takes, and the budgets the Ensemble runs with, in seconds.

    Attributes:
        step_s: How long an adapter call takes.
        hang_s: How long the dropped adapter's call takes: past its node timeout.
        budget_s: Each adapter role's call budget.
        margin_s: What each node's timeout adds to its call budget.
    """

    step_s: float = 0.6
    hang_s: float = 4.0
    budget_s: float = 2.0
    margin_s: float = 0.5


class ScriptedModel:
    """A local provider that answers the persona's adapted CV; the dropped role's call hangs."""

    def __init__(self, timings: Timings, *, sleep: Callable[[float], None] = time.sleep) -> None:
        """Script the replies' timing."""
        self._timings = timings
        self._sleep = sleep
        self.requests_sent = 0

    @property
    def enabled(self) -> bool:
        """Always: the scripted model needs no key."""
        return True

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        """The scripted input size; local rows are never counted."""
        return TOKENS.input_tokens

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        """Wait as scripted for ``row``'s role, then answer its reply.

        An adapter role answers the persona's adapted CV; the extractor, a faithful extraction
        of the candidate it is asked about; the Judge, a scoreline per survivor, ``recruiter``
        picked.
        """
        self.requests_sent += 1
        hangs = row.name == DROPPED.role.value
        self._sleep(self._timings.hang_s if hangs else self._timings.step_s)
        on_usage(TOKENS)
        if row.name == EXTRACTOR:
            return faithful_extractor(messages).model_dump_json()
        if row.name == JUDGE:
            return decision_for(judged_adapters(messages)).model_dump_json()
        return adapted_document().model_dump_json()


class NoProvider(ScriptedModel):
    """Every provider but the scripted one: disabled, so nothing can be sent anywhere."""

    @property
    def enabled(self) -> bool:
        """Never."""
        return False


class NoLedger:
    """A cost ledger that keeps nothing: the demo spends nothing and writes no database."""

    def month_to_date(self, month: str) -> int:
        """Nothing spent."""
        return 0

    def record(self, entry: CostEntry) -> None:
        """Kept nowhere."""

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        """Kept nowhere."""

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        """Nothing spent."""
        return ()


class GatewaySource:
    """The adaptation stage's seams over the gateway: the persona's inputs, one call, one gate."""

    def __init__(self, gateway: LLMGateway, extractor_budget_s: float) -> None:
        """Call through ``gateway``; each extractor call within ``extractor_budget_s``."""
        self._gateway = gateway
        self._extractor_budget_s = extractor_budget_s
        self._extract_prompt = load_prompt(EXTRACT_PROMPT_PATH)

    def inputs_of(self, target: Offer) -> AdaptInputs:
        """The persona's CV against ``target``, in English."""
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
        """One adapter call, exactly as the adaptation stage makes it."""
        if budget_s is None:
            raise ValueError("an Ensemble call always has a budget")
        return generate_candidate(self._gateway, inputs, messages, this_run, budget_s, role=role)

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        """The AD-11 gate, exactly as the adaptation stage runs it."""
        return gate_candidate(
            self._gateway,
            self._extract_prompt,
            inputs,
            candidate,
            this_run,
            self._extractor_budget_s if budget_s is None else budget_s,
        )


def build_gateway(timings: Timings, *, on_call: OnCall | None = None) -> Gateway:
    """The real gateway on the shipped routing, every local row answered by the script."""
    model = ScriptedModel(timings)
    providers: dict[Provider, ProviderClient] = {
        provider: model if provider is Provider.LMSTUDIO else NoProvider(timings)
        for provider in Provider
    }
    return Gateway(
        load_model_config(),
        providers,
        pricing=load_pricing(),
        ledger=NoLedger(),
        on_call=on_call,
    )


def build_ensemble(gateway: LLMGateway, timings: Timings) -> Ensemble:
    """The Ensemble on ``gateway``, every call within the demo's budget.

    Each adapter role, the extractor and the Judge share that budget.
    """
    roles = (*ADAPTER_ROLES.values(), LlmRole.CLAIM_EXTRACTOR, LlmRole.JUDGE)
    budgets = {role: timings.budget_s for role in roles}
    return Ensemble(
        GatewaySource(gateway, timings.budget_s),
        gateway=gateway,
        budgets=budgets,
        chain_versions=CHAINS,
        node_margin_s=timings.margin_s,
    )


def demo_offer() -> Offer:
    """The anonymised Offer the demo adapts the persona's CV to."""
    return offer(49, title="Solution Architect", description=DESCRIPTION)


class TraceIds(SpanExporter):
    """Hands every span to the real exporter, and keeps the trace id of each graph run."""

    def __init__(self, inner: SpanExporter) -> None:
        """Wrap the OTLP exporter."""
        self._inner = inner
        self.trace_ids: list[str] = []

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Note each root ``ensemble`` span's trace id, then export every span."""
        for span in spans:
            if span.name == GRAPH_NAME and span.parent is None and span.context is not None:
                self.trace_ids.append(format(span.context.trace_id, "032x"))
        return self._inner.export(spans)

    def shutdown(self) -> None:
        """Shut the real exporter down."""
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        """Flush the real exporter."""
        return self._inner.force_flush(timeout_millis)


def host_side(url: str) -> str:
    """``url``, with ``host.docker.internal`` read as ``localhost``: this runs on the host."""
    parts = urlsplit(url.strip().rstrip("/"))
    if (parts.hostname or "").lower() != CONTAINER_HOST:
        return urlunsplit(parts)
    netloc = HOST_SIDE if parts.port is None else f"{HOST_SIDE}:{parts.port}"
    return urlunsplit(parts._replace(netloc=netloc))


def traces_url(environ: Mapping[str, str]) -> str:
    """The collector: ``PROPULSE_TRACES_URL`` as seen from the host, Langfuse's by default."""
    return host_side(environ.get(TRACES_URL_VAR, "").strip() or DEFAULT_TRACES_URL)


def api_base(url: str) -> str:
    """The Langfuse web root of the collector ``url``: its scheme, host and port.

    Raises:
        ValueError: It is not an http(s) URL on this machine, or its port is malformed.
    """
    parts = urlsplit(url)
    _ = parts.port  # a malformed port raises ValueError only when read
    if parts.scheme not in ("http", "https") or not is_local_host(parts.hostname or ""):
        raise ValueError(
            "it must be an http(s) URL on this machine (localhost or a loopback address)"
        )
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def keychain_keys() -> tuple[str, str]:
    """The Langfuse public and secret keys, read from the OS keychain as the companion reads them.

    Raises:
        SystemExit: The keychain is unsafe or unreadable, or holds no Langfuse keys.
    """
    import keyring

    from companion.keys import CustodyError, ensure_safe_backend, read_langfuse_keys

    try:
        backend = keyring.get_keyring()
        ensure_safe_backend(backend)
        keys = read_langfuse_keys(backend)
    except CustodyError as error:
        raise SystemExit(f"{error.problem}. Remedy: {error.remedy}") from None
    if keys is None:
        raise SystemExit(
            "no Langfuse keys in the keychain. Remedy: uv run python -m companion key set langfuse"
        )
    return keys


def start_tracing(url: str, keys: tuple[str, str], *, content: bool) -> tuple[Tracing, TraceIds]:
    """Start the app's tracing session on ``url``, its OTLP exporter wrapped by :class:`TraceIds`.

    Raises:
        SystemExit: Tracing did not start; the reason was logged.
    """
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    from propulse.adapters.tracing.otel import (
        EXPORT_TIMEOUT_S,
        basic_authorization,
        traces_endpoint,
    )

    recorder = TraceIds(
        OTLPSpanExporter(
            endpoint=traces_endpoint(url),
            headers={"Authorization": basic_authorization(*keys)},
            timeout=EXPORT_TIMEOUT_S,
        )
    )
    settings = Settings(
        traces_url=url,
        traces_content=content,
        langfuse_public_key=SecretStr(keys[0]),
        langfuse_secret_key=SecretStr(keys[1]),
    )
    tracing = configure(settings, span_exporter=recorder)
    if tracing is None:
        raise SystemExit("tracing did not start: see the tracing.* line above")
    return tracing, recorder


def _kept_line(run: EnsembleRun, adapter: EnsembleAdapter, duration_ms: int) -> str:
    line = None if run.decision is None else run.decision.scoreline(adapter)
    scores = (
        ""
        if line is None
        else f"  scores {line.keyword_recall}/{line.narrative_coherence}/{line.tone_alignment}"
    )
    return f"  {adapter.value:<10} kept       {duration_ms} ms{scores}"


def describe_run(run: EnsembleRun) -> str:
    """One line per adapter (kept, discarded by its gates, or dropped), the winner, the status."""
    lines = [_kept_line(run, item.adapter, item.duration_ms) for item in run.survivors]
    lines += [
        f"  {item.adapter.value:<10} discarded  {', '.join(item.gates)}" for item in run.discarded
    ]
    lines += [f"  {item.adapter.value:<10} dropped    {item.reason}" for item in run.dropped]
    lines.append(f"  winner: {'none' if run.winner is None else run.winner.value}")
    lines.append(f"  status: {run.status.value}" + (f": {run.reason}" if run.reason else ""))
    return "\n".join(lines)


def run_demo(url: str, keys: tuple[str, str], *, content: bool, timings: Timings) -> str:
    """Run the traced Ensemble once on the demo Offer; return the graph run's trace id.

    Raises:
        SystemExit: Tracing did not start, or no graph span was exported.
    """
    tracing, recorder = start_tracing(url, keys, content=content)
    try:
        gateway = build_gateway(timings, on_call=tracing.record)
        run = build_ensemble(tracing.wrap(gateway), timings).run(demo_offer())
        tracing.flush()
    finally:
        tracing.shutdown()
    print(describe_run(run))  # noqa: T201 - a CLI's output
    if not recorder.trace_ids:
        raise SystemExit("no ensemble span was exported: is the collector up?")
    return recorder.trace_ids[-1]


@dataclass(frozen=True, slots=True)
class CheckRow:
    """One line of the check: what was checked, whether it passed, and what was found."""

    name: str
    passed: bool
    detail: str


def _when(value: object) -> datetime | None:
    """An ISO timestamp from the API, in UTC when it names no zone, or ``None``."""
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _children(observations: Sequence[Mapping[str, Any]], parent: object) -> list[Mapping[str, Any]]:
    return [item for item in observations if item.get("parentObservationId") == parent]


def _descendants(
    observations: Sequence[Mapping[str, Any]], ancestor: object
) -> list[Mapping[str, Any]]:
    """Every observation under ``ancestor``, at any depth: a node sits in its chain (4.2)."""
    found: list[Mapping[str, Any]] = []
    frontier = [ancestor]
    while frontier:
        children = [item for parent in frontier for item in _children(observations, parent)]
        found.extend(children)
        frontier = [item.get("id") for item in children]
    return found


def _named(items: Sequence[Mapping[str, Any]], name: str) -> list[Mapping[str, Any]]:
    return [item for item in items if item.get("name") == name]


def _root_row(
    observations: Sequence[Mapping[str, Any]],
) -> tuple[CheckRow, Mapping[str, Any] | None]:
    roots = _named(_children(observations, None), GRAPH_NAME)
    found = f"{len(roots)} root run(s) named {GRAPH_NAME}"
    return CheckRow("one ensemble root", len(roots) == 1, found), (roots[0] if roots else None)


def _adapter_rows(
    observations: Sequence[Mapping[str, Any]], root: Mapping[str, Any] | None
) -> tuple[list[CheckRow], dict[EnsembleAdapter, Mapping[str, Any]]]:
    under_root = [] if root is None else _descendants(observations, root.get("id"))
    nodes: dict[EnsembleAdapter, Mapping[str, Any]] = {}
    for adapter in EnsembleAdapter:
        named = _named(under_root, adapter.value)
        if len(named) == 1:
            nodes[adapter] = named[0]
    names = ", ".join(adapter.value for adapter in nodes) or "none"
    rows = [CheckRow("three adapter runs under it", len(nodes) == len(EnsembleAdapter), names)]
    spans = [(_when(item.get("startTime")), _when(item.get("endTime"))) for item in nodes.values()]
    starts = [start for start, _ in spans if start is not None]
    ends = [end for _, end in spans if end is not None]
    timed = len(starts) == len(ends) == len(EnsembleAdapter)
    overlap = timed and max(starts) < min(ends)
    detail = (
        f"last start {max(starts).time()} before first end {min(ends).time()}"
        if timed
        else "missing timings"
    )
    rows.append(CheckRow("they ran at overlapping times", overlap, detail))
    holding = [
        adapter
        for adapter, node in nodes.items()
        if len(_named(_children(observations, node.get("id")), adapter.role.value)) == 1
    ]
    rows.append(
        CheckRow(
            "each holds its llm span",
            len(holding) == len(EnsembleAdapter),
            ", ".join(f"{adapter.value} > {adapter.role.value}" for adapter in holding) or "none",
        )
    )
    return rows, nodes


def _dropped_row(nodes: Mapping[EnsembleAdapter, Mapping[str, Any]]) -> CheckRow:
    node = nodes.get(DROPPED)
    others = [item for adapter, item in nodes.items() if adapter is not DROPPED]
    if node is None:
        return CheckRow(f"{DROPPED.value} dropped, in error", False, f"no {DROPPED.value} run")
    level = str(node.get("level") or "")
    message = str(node.get("statusMessage") or "")
    marked = level == ERROR_LEVEL and DROP_REASON in message
    clean = all(item.get("level") != ERROR_LEVEL for item in others)
    return CheckRow(
        f"{DROPPED.value} dropped, in error",
        marked and clean,
        f"level {level or '-'}, {message or 'no status message'}"
        + ("" if clean else "; another adapter is in error too"),
    )


def _gate_rows(
    observations: Sequence[Mapping[str, Any]], root: Mapping[str, Any] | None
) -> CheckRow:
    """Each kept adapter's gate run under the root, holding its ``CLAIM_EXTRACTOR`` span."""
    under_root = [] if root is None else _descendants(observations, root.get("id"))
    kept = [adapter for adapter in EnsembleAdapter if adapter is not DROPPED]
    holding = []
    for adapter in kept:
        gates = _named(under_root, f"{adapter.value}_gate")
        if len(gates) == 1:
            spans = _named(_children(observations, gates[0].get("id")), EXTRACTOR)
            if len(spans) == 1:
                holding.append(adapter)
    return CheckRow(
        f"each kept adapter's gate holds its {EXTRACTOR} span",
        len(holding) == len(kept),
        ", ".join(f"{adapter.value}_gate > {EXTRACTOR}" for adapter in holding) or "none",
    )


def _judge_row(
    observations: Sequence[Mapping[str, Any]], root: Mapping[str, Any] | None
) -> CheckRow:
    """The ``judge`` run directly under the root, holding its ``JUDGE`` span (story 4.3)."""
    judges = [] if root is None else _named(_children(observations, root.get("id")), JUDGE_NODE)
    spans = [] if len(judges) != 1 else _named(_children(observations, judges[0].get("id")), JUDGE)
    return CheckRow(
        f"the {JUDGE_NODE} run under the root holds its {JUDGE} span",
        len(judges) == 1 and len(spans) == 1,
        f"{len(judges)} {JUDGE_NODE} run(s) under the root, {len(spans)} {JUDGE} span(s) in it",
    )


def _no_gate_row(observations: Sequence[Mapping[str, Any]]) -> CheckRow:
    found = _named(observations, DROPPED_GATE)
    return CheckRow(
        f"no gate after the dropped {DROPPED.value}",
        not found,
        f"{len(found)} {DROPPED_GATE} run(s)",
    )


def _handler_row(
    observations: Sequence[Mapping[str, Any]], root: Mapping[str, Any] | None
) -> CheckRow:
    found = (
        [] if root is None else _named(_descendants(observations, root.get("id")), ERROR_HANDLER)
    )
    return CheckRow(
        f"{ERROR_HANDLER} under the root",
        len(found) == 1,
        f"{len(found)} run(s)",
    )


def _distinct(raw: object) -> list[Mapping[str, Any]]:
    """The observations of ``raw`` that are objects, each id once, in order."""
    distinct: dict[object, Mapping[str, Any]] = {}
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, Mapping):
            distinct.setdefault(item.get("id"), item)
    return list(distinct.values())


def _text_row(trace: Mapping[str, Any], *, content: bool) -> CheckRow:
    name = "no CV or Offer text"
    if content:
        return CheckRow(name, True, "skipped: the demo ran with the content flag on")
    dumped = json.dumps(trace, ensure_ascii=False)
    found = [sentinel for sentinel in CV_SENTINELS if sentinel in dumped]
    detail = f"found {len(found)} of {len(CV_SENTINELS)} sentinels" if found else "none found"
    return CheckRow(name, not found, detail)


def check_trace(trace: Mapping[str, Any], *, content: bool = False) -> list[CheckRow]:
    """Check a Langfuse trace: its id and its observations, as :func:`fetch_trace` reads them.

    Args:
        trace: ``{"id": ..., "observations": [...]}``, each observation as
            ``GET /api/public/v2/observations`` returns it.
        content: The demo ran with ``PROPULSE_TRACES_CONTENT=1``: the text check is skipped.

    Returns:
        One row per check, in order.
    """
    observations = _distinct(trace.get("observations"))
    root_row, root = _root_row(observations)
    adapter_rows, nodes = _adapter_rows(observations, root)
    return [
        root_row,
        *adapter_rows,
        _dropped_row(nodes),
        _handler_row(observations, root),
        _gate_rows(observations, root),
        _judge_row(observations, root),
        _no_gate_row(observations),
        _text_row(trace, content=content),
    ]


def render(rows: Sequence[CheckRow]) -> str:
    """The pass/fail table, then the verdict."""
    width = max(len(row.name) for row in rows)
    lines = [
        f"  {'PASS' if row.passed else 'FAIL'}  {row.name:<{width}}  {row.detail}" for row in rows
    ]
    verdict = "PASS" if all(row.passed for row in rows) else "FAIL"
    return "\n".join([*lines, f"verdict: {verdict}"])


def _get(request: urllib.request.Request) -> dict[str, Any]:
    """One GET to the local Langfuse, decoded.

    Raises:
        ValueError: The body is not a JSON object.
    """
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:  # noqa: S310
        body = json.load(response)
    if not isinstance(body, dict):
        raise ValueError("the answer is not a JSON object")
    return body


def _observations(
    base: str, trace_id: str, token: str, get: Callable[[urllib.request.Request], dict[str, Any]]
) -> list[Any]:
    """Every observation of the trace, page after page, each id once; a repeated cursor stops."""
    found: list[Any] = []
    seen: set[str] = set()
    cursor: str | None = None
    while True:
        query = {"traceId": trace_id, "fields": OBSERVATION_FIELDS, "limit": str(PAGE_SIZE)}
        if cursor:
            query["cursor"] = cursor
        request = urllib.request.Request(  # noqa: S310 - a local http(s) URL, see api_base
            f"{base}{OBSERVATIONS_PATH}?{urlencode(query)}",
            headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
        )
        body = get(request)
        data = body.get("data")
        found.extend(data if isinstance(data, list) else ())
        meta = body.get("meta")
        cursor = meta.get("cursor") if isinstance(meta, dict) else None
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            return _distinct(found)
        seen.add(cursor)


def fetch_trace(  # noqa: PLR0913 - the doubles a test injects
    base: str,
    trace_id: str,
    keys: tuple[str, str],
    *,
    attempts: int = FETCH_ATTEMPTS,
    wait_s: float = FETCH_WAIT_S,
    sleep: Callable[[float], None] = time.sleep,
    get: Callable[[urllib.request.Request], dict[str, Any]] = _get,
) -> dict[str, Any]:
    """Read the trace's observations from Langfuse, waiting until every named one is there.

    It tries ``attempts`` times: a missing observation, a dropped connection or a body that is
    not JSON is tried again.

    Returns:
        ``{"id": trace_id, "observations": [...]}``.

    Raises:
        SystemExit: The trace never came back whole, or the API refused the keys.
    """
    token = base64.b64encode(f"{keys[0]}:{keys[1]}".encode()).decode("ascii")
    last = "no answer"
    for attempt in range(attempts):
        if attempt:
            sleep(wait_s)
        try:
            observations = _observations(base, trace_id, token, get)
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise SystemExit(f"Langfuse refused the keys (HTTP {error.code})") from None
            last = f"HTTP {error.code}"
            continue
        except (OSError, ValueError) as error:  # down, dropped, timed out, or not JSON
            last = type(error).__name__
            continue
        missing = REQUIRED_NAMES - {item.get("name") for item in observations}
        if not missing:
            return {"id": trace_id, "observations": observations}
        last = f"{len(observations)} observations so far, missing {', '.join(sorted(missing))}"
    raise SystemExit(f"the trace {trace_id} did not come back whole: {last}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--check", metavar="TRACE_ID", help="check this trace in Langfuse")
    parser.add_argument(
        "--content",
        action="store_true",
        help="the demo: trace the anonymised prompts and outputs too; the check: skip the "
        "text check (also from PROPULSE_TRACES_CONTENT=1)",
    )
    return parser


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    """Run the demo, or check a trace; 0 when it worked, 1 when the check failed."""
    args = _parser().parse_args(argv)
    content = bool(args.content) or environ.get(CONTENT_VAR, "").strip() == "1"
    try:
        url = traces_url(environ)
        base = api_base(url)
    except ValueError as error:
        raise SystemExit(
            f"{TRACES_URL_VAR} cannot be used: {error}. Remedy: set it to a collector on this "
            f"machine, such as {DEFAULT_TRACES_URL}"
        ) from None
    keys = keychain_keys()
    if args.check:
        rows = check_trace(fetch_trace(base, args.check, keys), content=content)
        print(render(rows))  # noqa: T201 - a CLI's output
        return 0 if all(row.passed for row in rows) else 1
    trace_id = run_demo(url, keys, content=content, timings=Timings())
    print(f"trace id: {trace_id}")  # noqa: T201 - a CLI's output
    print(f"open {base} > Traces, then check it:")  # noqa: T201
    print(f"  uv run python scripts/demo_ensemble_trace.py --check {trace_id}")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
