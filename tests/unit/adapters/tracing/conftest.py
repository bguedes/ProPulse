"""Fixtures for the tracing adapter: an audit sink, an in-memory span exporter, a session."""

from collections.abc import Callable, Iterator

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from propulse import observability
from propulse.adapters.tracing import Tracing, configure
from propulse.config.settings import Settings
from tests.fixtures.cv.fakes import RecordingSink

TRACES_URL = "http://host.docker.internal:3000/api/public/otel"
PUBLIC_KEY = "pk-lf-sentinel-public"
SECRET_KEY = "sk-lf-sentinel-secret"

type StartTracing = Callable[..., Tracing]


def traced_settings(*, content: bool = False, url: str = TRACES_URL) -> Settings:
    """Settings with tracing on: the URL and both Langfuse keys."""
    return Settings(
        traces_url=url,
        traces_content=content,
        langfuse_public_key=SecretStr(PUBLIC_KEY),
        langfuse_secret_key=SecretStr(SECRET_KEY),
    )


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def start_tracing(exporter: InMemorySpanExporter) -> Iterator[StartTracing]:
    """Start a session on the in-memory exporter; every session is shut down afterwards."""
    started: list[Tracing] = []

    def start(*, content: bool = False, environ: dict[str, str] | None = None) -> Tracing:
        tracing = configure(
            traced_settings(content=content),
            environ={} if environ is None else environ,
            span_exporter=exporter,
        )
        assert tracing is not None
        started.append(tracing)
        return tracing

    yield start
    for tracing in started:
        tracing.shutdown()
