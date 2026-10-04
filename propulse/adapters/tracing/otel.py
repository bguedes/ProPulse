"""The running tracing session: LangSmith SDK in OpenTelemetry-only mode, OTLP/HTTP export.

Imported by :func:`propulse.adapters.tracing.configure` only when tracing is on.

- The OTLP exporter posts protobuf to ``<url>/v1/traces`` with ``Authorization: Basic
  base64(public:secret)``. The header is built here, in memory: it is never written to a file,
  to the environment, to a log or to a span.
- The LangSmith client runs with ``tracing_mode="otel"``, no API key, and its API URL set to the
  collector, so even a stray REST call could only reach the one declared host (AD-5). While the
  session runs, the SDK's switches ``LANGSMITH_TRACING``, ``LANGSMITH_OTEL_ENABLED`` and
  ``LANGSMITH_OTEL_ONLY`` are set, ``LANGSMITH_ENDPOINT`` names the collector, and any LangSmith
  API key or other endpoint variable is removed, so a client the SDK builds by itself (the
  Ensemble's LangChain runs, story 4.1) takes the same path. Their previous values come back at
  shutdown, or when the start fails.
- A run that ended in error is exported with the ``ERROR`` status, which the SDK loses on a
  long run's span (story 4.9, :mod:`propulse.adapters.tracing.status`).
- A tracing failure never reaches a stage. Every failure is counted, the first included; the
  first one in the process also emits ``tracing.export_failed`` (a warning naming the error type
  only), and :meth:`OtelTracing.shutdown` emits ``tracing.export_failures`` with the total.
- Shutdown takes at most :data:`SHUTDOWN_BUDGET_S` seconds in all, under Compose's stop grace,
  even with the collector down; a flush that does not finish counts as a failure.
"""

import base64
import contextlib
import threading
import time
from collections.abc import Callable, MutableMapping, Sequence
from typing import Final
from urllib.parse import urlsplit

import langsmith
from langsmith import Client
from langsmith import utils as ls_utils
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

from propulse import observability
from propulse.adapters.tracing.status import with_error_statuses
from propulse.adapters.tracing.traced_gateway import TracedGateway, record_call
from propulse.domain.components import Component
from propulse.domain.llm_calls import LlmCallRecord
from propulse.ports.llm import LLMGateway

TRACES_PATH: Final = "/v1/traces"
SERVICE: Final = "propulse"
EXPORT_TIMEOUT_S: Final = 3.0
FLUSH_TIMEOUT_S: Final = 5.0
FLUSH_TIMEOUT_MS: Final = 5_000
SHUTDOWN_BUDGET_S: Final = 5.0
"""The whole shutdown, flushes included: under Compose's 10-second stop grace."""
EXPORT_FAILED_EVENT: Final = "tracing.export_failed"
EXPORT_FAILURES_EVENT: Final = "tracing.export_failures"
STARTED_EVENT: Final = "tracing.started"
EXPORT_REFUSED: Final = "ExportRefused"
"""The error type named when the exporter answered failure without raising."""
FLUSH_INCOMPLETE: Final = "FlushIncomplete"
"""The error type named when a flush did not finish exporting."""
SHUTDOWN_TIMEOUT: Final = "ShutdownTimeout"
"""The error type named when shutdown ran out of its budget."""
CONTENT_SUFFIX: Final = ", with prompts and outputs"
SDK_SWITCHES: Final = {
    "LANGSMITH_TRACING": "true",
    "LANGSMITH_OTEL_ENABLED": "true",
    "LANGSMITH_OTEL_ONLY": "true",
}
SDK_ENDPOINT_VARIABLE: Final = "LANGSMITH_ENDPOINT"
SDK_REMOVED_VARIABLES: Final = (
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "LANGCHAIN_ENDPOINT",
    "LANGSMITH_RUNS_ENDPOINTS",
)


def traces_endpoint(url: str) -> str:
    """The OTLP traces endpoint of the collector at ``url``: ``<url>/v1/traces``."""
    return f"{url.rstrip('/')}{TRACES_PATH}"


def basic_authorization(public_key: str, secret_key: str) -> str:
    """The ``Authorization`` header value Langfuse expects: ``Basic base64(public:secret)``."""
    token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
    return f"Basic {token}"


class _Failures:
    """Counts every tracing failure, the first included; the first one is also emitted."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._count = 0

    @property
    def count(self) -> int:
        """How many failures were counted, the first included."""
        with self._lock:
            return self._count

    def note(self, error_type: str) -> None:
        """Count one failure; emit it too when it is the first. Never raises."""
        with self._lock:
            self._count += 1
            first = self._count == 1
        if first:
            with contextlib.suppress(Exception):  # reporting must not fail the export thread
                observability.emit(
                    EXPORT_FAILED_EVENT,
                    component=Component.GATEWAY,
                    level="warning",
                    status="failed",
                    payload={"error_type": error_type},
                )

    def note_error(self, error: BaseException) -> None:
        """Count one failure, named by its exception's type only."""
        self.note(type(error).__name__)


class _GuardedExporter(SpanExporter):
    """Delegates to the real exporter; a failure is counted, never raised."""

    def __init__(self, inner: SpanExporter, failures: _Failures) -> None:
        self._inner = inner
        self._failures = failures

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Export ``spans``, each failed run in error; a raise or a failure result is counted.

        A run that ended in error keeps its ``ERROR`` status, which the SDK loses on a long
        run (:mod:`propulse.adapters.tracing.status`). A raise or a failure result is counted
        and answered ``FAILURE``.
        """
        try:
            result = self._inner.export(with_error_statuses(spans))
        except Exception as err:  # the collector is down, or anything else: counted only
            self._failures.note_error(err)
            return SpanExportResult.FAILURE
        if result is not SpanExportResult.SUCCESS:
            self._failures.note(EXPORT_REFUSED)
        return result

    def shutdown(self) -> None:
        """Shut the real exporter down; never raises."""
        with contextlib.suppress(Exception):
            self._inner.shutdown()

    def force_flush(self, timeout_millis: int = FLUSH_TIMEOUT_MS) -> bool:
        """Flush the real exporter; ``False`` when it failed."""
        try:
            return self._inner.force_flush(timeout_millis)
        except Exception:  # reported by the caller as an unfinished flush
            return False


def _left(deadline: float) -> float:
    """The seconds left before ``deadline``, never negative."""
    return max(0.0, deadline - time.monotonic())


class OtelTracing:
    """One tracing session: the tracer provider, the LangSmith client, and the failure count."""

    def __init__(  # noqa: PLR0913 - the session's parts, built by start
        self,
        url: str,
        provider: TracerProvider,
        client: Client,
        failures: _Failures,
        *,
        content: bool,
        restore: Callable[[], None],
    ) -> None:
        """Hold the session's parts; built by :func:`start`."""
        self._host = urlsplit(url).hostname or ""
        self._provider = provider
        self._client = client
        self._failures = failures
        self._content = content
        self._restore = restore

    @property
    def client(self) -> Client:
        """The LangSmith client every traced run goes through."""
        return self._client

    @property
    def collector(self) -> str:
        """The collector's host, plus ``with prompts and outputs`` when the content flag is on."""
        return f"{self._host}{CONTENT_SUFFIX if self._content else ''}"

    def record(self, record: LlmCallRecord) -> None:
        """The gateway's ``on_call`` hook: keep the record for the call's span."""
        record_call(record)

    def wrap(self, gateway: LLMGateway) -> LLMGateway:
        """The gateway, with one ``llm`` span per call."""
        return TracedGateway(
            gateway, self._client, content=self._content, on_failure=self._failures.note_error
        )

    def destination_hosts(self) -> frozenset[str]:
        """Exactly the collector's host (AD-5)."""
        return frozenset({self._host})

    def flush(self) -> None:
        """Hand every finished run to the exporter and export it now; never raises."""
        self._flush(time.monotonic() + FLUSH_TIMEOUT_S)

    def _flush(self, deadline: float) -> None:
        """Flush the client then the provider before ``deadline``; an unfinished flush counts."""
        try:
            self._client.flush(timeout=_left(deadline))
            if not self._provider.force_flush(round(_left(deadline) * 1000)):
                self._failures.note(FLUSH_INCOMPLETE)
        except Exception as err:  # never reaches the app
            self._failures.note_error(err)

    def _drain(self, deadline: float) -> None:
        """Flush, then stop the client and the provider; runs on its own thread."""
        self._flush(deadline)
        with contextlib.suppress(Exception):
            self._client.close(timeout=_left(deadline))
        with contextlib.suppress(Exception):
            self._provider.shutdown()

    def shutdown(self) -> None:
        """Stop within :data:`SHUTDOWN_BUDGET_S`, restore the SDK's settings, emit the total.

        Never raises.
        """
        deadline = time.monotonic() + SHUTDOWN_BUDGET_S
        drain = threading.Thread(target=self._drain, args=(deadline,), daemon=True)
        try:
            drain.start()
            drain.join(_left(deadline))
            if drain.is_alive():  # the collector is too slow: give up; the thread is a daemon
                self._failures.note(SHUTDOWN_TIMEOUT)
        except Exception as err:  # never reaches the app
            self._failures.note_error(err)
        self._restore()
        failed = self._failures.count
        if failed:
            with contextlib.suppress(Exception):
                observability.emit(
                    EXPORT_FAILURES_EVENT,
                    component=Component.GATEWAY,
                    level="warning",
                    status="failed",
                    payload={"failed_count": failed},
                )


def _clear_sdk_cache() -> None:
    """Forget what the SDK read from the environment before; never raises."""
    clear = getattr(ls_utils.get_env_var, "cache_clear", None)
    if callable(clear):
        with contextlib.suppress(Exception):
            clear()


def _switch_sdk_to_otel_only(environ: MutableMapping[str, str], url: str) -> Callable[[], None]:
    """Point the SDK at the collector, OTel-only, with no LangSmith key; return the undo.

    The undo puts every touched variable back as it was, clears the SDK's global client and
    its cached reads. It never raises.
    """
    touched = (*SDK_SWITCHES, SDK_ENDPOINT_VARIABLE, *SDK_REMOVED_VARIABLES)
    previous = {name: environ.get(name) for name in touched}
    for name in SDK_REMOVED_VARIABLES:
        environ.pop(name, None)
    environ.update({**SDK_SWITCHES, SDK_ENDPOINT_VARIABLE: url})
    _clear_sdk_cache()

    def restore() -> None:
        with contextlib.suppress(Exception):
            langsmith.configure(client=None, enabled=None)
        for name, value in previous.items():
            with contextlib.suppress(Exception):
                if value is None:
                    environ.pop(name, None)
                else:
                    environ[name] = value
        _clear_sdk_cache()

    return restore


def _abandon(
    client: Client | None, provider: TracerProvider | None, restore: Callable[[], None] | None
) -> None:
    """Stop what a failed start built, without waiting on the collector; never raises."""
    if client is not None:
        with contextlib.suppress(Exception):
            client.close(timeout=0)
    if provider is not None:
        with contextlib.suppress(Exception):
            provider.shutdown()
    if restore is not None:
        restore()


def start(
    url: str,
    keys: tuple[str, str],
    *,
    content: bool,
    environ: MutableMapping[str, str],
    span_exporter: SpanExporter | None = None,
) -> OtelTracing:
    """Start the session: the OTLP exporter, the tracer provider and the LangSmith client.

    A failure part-way stops what was started and restores the environment before it is
    raised, so nothing leaks.

    Args:
        url: The collector's URL, ``PROPULSE_TRACES_URL``.
        keys: The Langfuse public and secret keys.
        content: Whether spans carry the messages and the output.
        environ: Where the SDK's switches are written.
        span_exporter: Replaces the OTLP exporter; an in-memory one in tests.

    Returns:
        The running session.
    """
    failures = _Failures()
    provider: TracerProvider | None = None
    client: Client | None = None
    restore: Callable[[], None] | None = None
    try:
        exporter = span_exporter or OTLPSpanExporter(
            endpoint=traces_endpoint(url),
            headers={"Authorization": basic_authorization(*keys)},
            timeout=EXPORT_TIMEOUT_S,
        )
        provider = TracerProvider(resource=Resource(attributes={SERVICE_NAME: SERVICE}))
        provider.add_span_processor(BatchSpanProcessor(_GuardedExporter(exporter, failures)))
        restore = _switch_sdk_to_otel_only(environ, url)
        client = Client(
            api_url=url,
            api_key=None,
            tracing_mode="otel",
            otel_tracer_provider=provider,
            info={},
        )
        langsmith.configure(client=client, enabled=True)
        observability.emit(
            STARTED_EVENT,
            component=Component.GATEWAY,
            status="on",
            payload={"collector_host": urlsplit(url).hostname or "", "content": content},
        )
    except BaseException:
        _abandon(client, provider, restore)
        raise
    return OtelTracing(url, provider, client, failures, content=content, restore=restore)
