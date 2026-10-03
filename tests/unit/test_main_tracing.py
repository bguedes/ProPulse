"""Story 4.8 at boot: off imports nothing; on wraps the gateway and lists the collector."""

import sys
from pathlib import Path
from typing import Any

import pytest

from propulse import main as entry
from propulse.config.settings import Settings
from propulse.domain.llm_calls import LlmCallRecord
from propulse.ports.llm import LLMGateway
from tests.fixtures.boot import CaptureServe, Probe, inference_env

URL = "http://host.docker.internal:3000/api/public/otel"
TRACES_LINE = "Traces leave the app for: host.docker.internal (OTLP over HTTP, ADR-0011)"
BLOCKED = (
    "langsmith",
    "opentelemetry",
    "propulse.adapters.tracing.otel",
    "propulse.adapters.tracing.traced_gateway",
)


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return inference_env(monkeypatch, tmp_path)


class FakeTracing:
    """Records what boot asks of a tracing session."""

    def __init__(self, log: list[str], collector: str = "host.docker.internal") -> None:
        self.log = log
        self.collector = collector
        self.wrapped: list[LLMGateway] = []

    def record(self, record: LlmCallRecord) -> None:
        self.log.append("record")

    def wrap(self, gateway: LLMGateway) -> LLMGateway:
        self.wrapped.append(gateway)
        return gateway

    def destination_hosts(self) -> frozenset[str]:
        return frozenset({"host.docker.internal"})

    def flush(self) -> None:
        self.log.append("flush")

    def shutdown(self) -> None:
        self.log.append("shutdown")


def test_off_boots_without_importing_or_building_any_tracing(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PROPULSE_TRACES_URL", raising=False)
    for name in BLOCKED:
        monkeypatch.setitem(sys.modules, name, None)  # any import of them now fails
    built: list[dict[str, Any]] = []
    real_build = entry.build_gateway

    def tracking_build(settings: Settings, config: object, **wiring: Any) -> object:  # noqa: ANN401
        built.append(wiring)
        return real_build(settings, config, **wiring)  # type: ignore[arg-type]

    monkeypatch.setattr(entry, "build_gateway", tracking_build)

    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK

    [wiring] = built
    assert wiring["on_call"] is None
    out = capsys.readouterr().out
    assert "Traces leave" not in out
    assert "tracing." not in out


def test_on_wraps_the_gateway_lists_the_collector_and_shuts_down_after_the_gateway(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_TRACES_URL", URL)
    monkeypatch.setenv("PROPULSE_LANGFUSE_PUBLIC_KEY", "pk-lf-boot")
    monkeypatch.setenv("PROPULSE_LANGFUSE_SECRET_KEY", "sk-lf-boot")
    log: list[str] = []
    tracing = FakeTracing(log)
    configured: list[Settings] = []

    def fake_configure(settings: Settings) -> FakeTracing:
        configured.append(settings)
        return tracing

    monkeypatch.setattr(entry, "configure_tracing", fake_configure)
    built: list[dict[str, Any]] = []
    real_build = entry.build_gateway

    def tracking_build(settings: Settings, config: object, **wiring: Any) -> object:  # noqa: ANN401
        built.append(wiring)
        gateway = real_build(settings, config, **wiring)  # type: ignore[arg-type]
        real_close = gateway.close
        monkeypatch.setattr(gateway, "close", lambda: (log.append("close"), real_close()))
        return gateway

    monkeypatch.setattr(entry, "build_gateway", tracking_build)

    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK

    [settings] = configured
    assert settings.traces_url == URL
    [wiring] = built
    assert wiring["on_call"] == tracing.record
    assert len(tracing.wrapped) == 1
    assert log == ["close", "shutdown"]
    out = capsys.readouterr().out
    assert TRACES_LINE in out.splitlines()
    assert "pk-lf-boot" not in out and "sk-lf-boot" not in out


def test_the_url_without_keys_boots_untraced_with_one_warning(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROPULSE_TRACES_URL", URL)
    monkeypatch.delenv("PROPULSE_LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("PROPULSE_LANGFUSE_SECRET_KEY", raising=False)
    for name in BLOCKED:
        monkeypatch.setitem(sys.modules, name, None)

    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK

    out = capsys.readouterr().out
    assert out.count('"event":"tracing.misconfigured"') == 1
    assert "Traces leave" not in out


def _traced_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_TRACES_URL", URL)
    monkeypatch.setenv("PROPULSE_LANGFUSE_PUBLIC_KEY", "pk-lf-boot")
    monkeypatch.setenv("PROPULSE_LANGFUSE_SECRET_KEY", "sk-lf-boot")


def test_a_session_that_failed_to_start_is_not_listed(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _traced_env(monkeypatch)
    monkeypatch.setattr(entry, "configure_tracing", lambda settings: None)  # start_failed

    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK

    assert "Traces leave" not in capsys.readouterr().out


def test_the_banner_says_when_prompts_and_outputs_are_traced(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _traced_env(monkeypatch)
    label = "host.docker.internal, with prompts and outputs"
    monkeypatch.setattr(entry, "configure_tracing", lambda settings: FakeTracing([], label))

    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK

    assert f"Traces leave the app for: {label} (OTLP over HTTP, ADR-0011)" in (
        capsys.readouterr().out.splitlines()
    )


def test_a_gateway_that_cannot_be_built_still_shuts_tracing_down(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _traced_env(monkeypatch)
    log: list[str] = []
    monkeypatch.setattr(entry, "configure_tracing", lambda settings: FakeTracing(log))

    def broken_build(settings: Settings, config: object, **wiring: Any) -> object:  # noqa: ANN401
        raise RuntimeError("no gateway")

    monkeypatch.setattr(entry, "build_gateway", broken_build)

    with pytest.raises(RuntimeError, match="no gateway"):
        entry.main(CaptureServe(), probe=Probe())

    assert log == ["shutdown"]


def test_a_gateway_close_that_raises_still_shuts_tracing_down(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _traced_env(monkeypatch)
    log: list[str] = []
    monkeypatch.setattr(entry, "configure_tracing", lambda settings: FakeTracing(log))
    real_build = entry.build_gateway

    def raising_close_build(settings: Settings, config: object, **wiring: Any) -> object:  # noqa: ANN401
        gateway = real_build(settings, config, **wiring)  # type: ignore[arg-type]

        def close() -> None:
            raise OSError("close broke")

        monkeypatch.setattr(gateway, "close", close)
        return gateway

    monkeypatch.setattr(entry, "build_gateway", raising_close_build)

    assert entry.main(CaptureServe(), probe=Probe()) == entry.EXIT_OK

    assert log == ["shutdown"]
    assert "app.stop_failed" in capsys.readouterr().out
