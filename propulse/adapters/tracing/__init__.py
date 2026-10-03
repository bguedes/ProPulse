"""Opt-in tracing of every model call, to the user's own collector (story 4.8, ADR-0011, AD-32).

Imported only by the composition root. Tracing is **off by default**: without
``PROPULSE_TRACES_URL`` :func:`configure` returns ``None`` before importing anything, so no
``langsmith`` or ``opentelemetry`` module is loaded, no object is constructed and no thread is
started. With a URL whose host is not this machine, or without both Langfuse keys, it stays
off and emits one ``tracing.misconfigured`` warning naming the reason and the remedy.

When on, :mod:`propulse.adapters.tracing.otel` runs the LangSmith SDK in OpenTelemetry-only
mode, with no LangSmith account or API key, and exports OTLP over HTTP (protobuf) to
``<PROPULSE_TRACES_URL>/v1/traces``, authenticated with ``Basic base64(public:secret)`` built in
process and never written anywhere. Each gateway call is one ``llm`` span named by its role,
carrying metadata and hashes; the messages and the output only with ``PROPULSE_TRACES_CONTENT=1``.
This package is the only place allowed to import ``langsmith`` or ``opentelemetry`` (with the
Ensemble, later), which an import-linter contract enforces.
"""

import os
from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Final, Protocol
from urllib.parse import urlsplit

from propulse import observability
from propulse.config.hosted import langfuse_keys
from propulse.config.settings import (
    LANGFUSE_PUBLIC_KEY_VAR,
    LANGFUSE_SECRET_KEY_VAR,
    Settings,
)
from propulse.domain.brief import is_local_host
from propulse.domain.components import Component
from propulse.domain.llm_calls import LlmCallRecord
from propulse.observability.envelope import PayloadInput
from propulse.ports.llm import LLMGateway

if TYPE_CHECKING:
    from opentelemetry.sdk.trace.export import SpanExporter

MISCONFIGURED_EVENT: Final = "tracing.misconfigured"
START_FAILED_EVENT: Final = "tracing.start_failed"
KEYS_MISSING_REASON: Final = "the Langfuse keys did not reach the container"
NOT_LOCAL_REASON: Final = "the collector's host is not on this machine"
NOT_LOCAL_REMEDY: Final = (
    "point PROPULSE_TRACES_URL at a collector on this machine (localhost, a loopback address or "
    "host.docker.internal), such as http://host.docker.internal:3000/api/public/otel"
)
MISCONFIGURED_REMEDY: Final = (
    "tracing is off: run `uv run python -m companion key set langfuse`, then start ProPulse "
    "again with `uv run python -m companion start`"
)


class Tracing(Protocol):
    """A running tracing session: wraps the gateway, receives its records, and shuts down."""

    def record(self, record: LlmCallRecord) -> None:
        """Receive one gateway call's final record; the gateway's ``on_call`` hook."""
        ...

    def wrap(self, gateway: LLMGateway) -> LLMGateway:
        """The gateway, with one ``llm`` span per call."""
        ...

    @property
    def collector(self) -> str:
        """What the start banner names: the collector's host, and whether text is traced."""
        ...

    def destination_hosts(self) -> frozenset[str]:
        """Every host the exporter may send to: exactly the collector's (AD-5)."""
        ...

    def flush(self) -> None:
        """Export every finished span now; never raises."""
        ...

    def shutdown(self) -> None:
        """Flush, stop the exporter, and emit the failure count if any; never raises."""
        ...


def _misconfigured(reason: str, remedy: str, missing: list[str] | None = None) -> None:
    """Emit the one ``tracing.misconfigured`` warning: the reason and the remedy, no value."""
    payload: dict[str, PayloadInput] = {"reason": reason, "remedy": remedy}
    if missing is not None:
        payload["missing"] = list(missing)
    observability.emit(
        MISCONFIGURED_EVENT,
        component=Component.GATEWAY,
        level="warning",
        status="off",
        payload=payload,
    )


def configure(
    settings: Settings,
    *,
    environ: MutableMapping[str, str] | None = None,
    span_exporter: "SpanExporter | None" = None,
) -> Tracing | None:
    """Start tracing when ``PROPULSE_TRACES_URL`` names this machine and both keys are set.

    A collector whose host is not this machine (``localhost``, a loopback address or
    ``host.docker.internal``), or missing Langfuse keys, leave tracing off with one
    ``tracing.misconfigured`` warning naming the reason and the remedy.

    Args:
        settings: The settings: the collector URL, the content flag and the Langfuse keys.
        environ: Where the LangSmith SDK's switches are written; the process environment by
            default. No key is ever written there.
        span_exporter: Replaces the OTLP exporter; an in-memory one in tests.

    Returns:
        The tracing session, or ``None`` when tracing is off. Nothing is imported or
        constructed without the URL. A session that cannot start emits
        ``tracing.start_failed``, naming the error type only, and the app runs untraced.
    """
    if settings.traces_url is None:
        return None
    host = urlsplit(settings.traces_url).hostname or ""
    if not is_local_host(host):  # traces stay on this machine (ADR-0011)
        _misconfigured(NOT_LOCAL_REASON, NOT_LOCAL_REMEDY)
        return None
    keys = langfuse_keys(settings)
    if keys is None:
        missing = [
            name
            for name, value in (
                (LANGFUSE_PUBLIC_KEY_VAR, settings.langfuse_public_key),
                (LANGFUSE_SECRET_KEY_VAR, settings.langfuse_secret_key),
            )
            if value is None or not value.get_secret_value().strip()
        ]
        _misconfigured(KEYS_MISSING_REASON, MISCONFIGURED_REMEDY, missing=missing)
        return None
    try:
        from propulse.adapters.tracing.otel import start  # here: tracing off imports nothing

        return start(
            settings.traces_url,
            keys,
            content=settings.traces_content,
            environ=os.environ if environ is None else environ,
            span_exporter=span_exporter,
        )
    except Exception as err:  # tracing must never stop the app: it runs untraced instead
        observability.emit(
            START_FAILED_EVENT,
            component=Component.GATEWAY,
            level="warning",
            status="off",
            payload=observability.describe_error(err),
        )
        return None


__all__ = [
    "MISCONFIGURED_EVENT",
    "MISCONFIGURED_REMEDY",
    "START_FAILED_EVENT",
    "Tracing",
    "configure",
]
