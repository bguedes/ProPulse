"""Story 4.8: the tracing settings, the collector the start lists, and the banner line."""

import io
from collections.abc import Callable

import pytest
from pydantic import SecretStr, ValidationError

from propulse import observability
from propulse.config.hosted import langfuse_keys
from propulse.config.settings import (
    LANGFUSE_PUBLIC_KEY_VAR,
    LANGFUSE_SECRET_KEY_VAR,
    TRACES_CONTENT_VAR,
    TRACES_URL_VAR,
    Settings,
)
from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    evaluate,
)
from propulse.observability.projection import TRACES_LINE, render_hosted_lines

URL = "http://host.docker.internal:3000/api/public/otel"


def _on(**changes: object) -> Settings:
    fields: dict[str, object] = {
        "traces_url": URL,
        "langfuse_public_key": SecretStr("pk-lf-1"),
        "langfuse_secret_key": SecretStr("sk-lf-1"),
        **changes,
    }
    return Settings.model_validate(fields)


def test_tracing_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (TRACES_URL_VAR, TRACES_CONTENT_VAR, LANGFUSE_PUBLIC_KEY_VAR):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()

    assert settings.traces_url is None
    assert settings.traces_content is False


def test_the_settings_read_the_four_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(TRACES_URL_VAR, URL + "/")
    monkeypatch.setenv(TRACES_CONTENT_VAR, "1")
    monkeypatch.setenv(LANGFUSE_PUBLIC_KEY_VAR, "pk-lf-env")
    monkeypatch.setenv(LANGFUSE_SECRET_KEY_VAR, "sk-lf-env")

    settings = Settings()

    assert settings.traces_url == URL
    assert settings.traces_content is True
    assert langfuse_keys(settings) == ("pk-lf-env", "sk-lf-env")
    assert "sk-lf-env" not in repr(settings)


@pytest.mark.parametrize("value", ["", "   ", "	"])
def test_a_blank_url_counts_as_unset(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(TRACES_URL_VAR, value)

    assert Settings().traces_url is None
    assert Settings(traces_url=value).traces_url is None


@pytest.mark.parametrize(
    "url",
    [
        "ftp://host/otel",
        "host.docker.internal:3000",
        "http:///otel",
        "http://user:pw@host/otel",
        "http://host/otel?x=1",
        "http://host/otel#frag",
        "http://host:notaport/otel",
    ],
)
def test_a_url_that_is_not_plain_http_is_refused_without_echoing_it(url: str) -> None:
    with pytest.raises(ValidationError) as raised:
        Settings(traces_url=url)

    assert "http or https URL" in str(raised.value)
    assert url not in str(raised.value.errors(include_input=False))


def test_https_is_accepted() -> None:
    assert Settings(traces_url="https://traces.example/otel").traces_url == (
        "https://traces.example/otel"
    )


@pytest.mark.parametrize(
    ("public", "secret"),
    [(None, "sk-lf-1"), ("pk-lf-1", None), ("  ", "sk-lf-1"), ("pk-lf-1", "")],
)
def test_without_both_keys_there_are_no_langfuse_keys(
    public: str | None, secret: str | None
) -> None:
    settings = _on(
        langfuse_public_key=None if public is None else SecretStr(public),
        langfuse_secret_key=None if secret is None else SecretStr(secret),
    )

    assert langfuse_keys(settings) is None


def test_with_both_keys_they_are_read_stripped() -> None:
    assert langfuse_keys(_on(langfuse_secret_key=SecretStr(" sk-lf-1 "))) == ("pk-lf-1", "sk-lf-1")


def test_the_banner_names_the_collector_only_when_tracing_is_on() -> None:
    off = render_hosted_lines(())
    on = render_hosted_lines((), collector="host.docker.internal")

    assert off == ["Roles that leave the machine: none - everything runs locally"]
    assert on == [*off, TRACES_LINE.format(host="host.docker.internal")]
    assert render_hosted_lines((), collector="h\nx")[-1].count("\n") == 0


def test_the_start_and_the_gate_report_write_the_collector_line() -> None:
    report = evaluate(
        {precondition: _passing(precondition) for precondition in ORDER},
        (),
        "host.docker.internal",
    )
    stream = io.StringIO()

    assert report.trace_collector == "host.docker.internal"
    assert observability.write_hosted_routes(
        report.hosted, collector=report.trace_collector, stream=stream
    )
    assert "Traces leave the app for: host.docker.internal" in stream.getvalue()
    gate = io.StringIO()
    assert observability.write_gate_report(report, stream=gate)
    assert "Traces leave the app for: host.docker.internal" in gate.getvalue()
    assert GateReport(results=report.results).trace_collector is None


def _passing(precondition: Precondition) -> Callable[[], CheckResult]:
    return lambda: CheckResult(precondition=precondition, outcome=CheckOutcome.PASS, resolved="ok")
