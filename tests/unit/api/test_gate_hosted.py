"""The roles that leave the machine, on the gate page, in ``/api/gate`` and in the projection."""

import io

from fastapi.testclient import TestClient

from propulse.api.app import create_app, report_data
from propulse.api.gate_page import render_gate_page
from propulse.domain.llm import HostedRoute, LlmRole, Provider
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.observability import render_hosted_lines, write_gate_report
from propulse.observability.projection import write_hosted_routes

ROUTES = (
    HostedRoute(
        role=LlmRole.SCORER,
        provider=Provider.OPENAI_COMPATIBLE,
        endpoint="openrouter",
        model="openai/gpt-oss-120b",
        data_policy="an aggregator <sees> each request",
    ),
    HostedRoute(
        role=LlmRole.JUDGE,
        provider=Provider.ANTHROPIC,
        model="claude-opus-5",
        data_policy="commercial terms é",
        fallback=True,
    ),
)


def _report(outcome: CheckOutcome, routes: tuple[HostedRoute, ...] = ROUTES) -> GateReport:
    results = tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
    if outcome is CheckOutcome.FAIL:
        results = (
            CheckResult(
                precondition=Precondition.KEYCHAIN,
                outcome=CheckOutcome.FAIL,
                resolved="k",
                remedy="fix it",
            ),
            *(
                CheckResult(precondition=item, outcome=CheckOutcome.BLOCKED, resolved="not checked")
                for item in tuple(Precondition)[1:]
            ),
        )
    return GateReport(results=results, hosted=routes)


def test_the_ready_page_lists_each_route_with_its_note_escaped() -> None:
    page = render_gate_page(_report(CheckOutcome.PASS))

    assert "<h2>Roles that leave the machine</h2>" in page
    assert "SCORER → openrouter · openai/gpt-oss-120b" in page
    assert "JUDGE → anthropic · claude-opus-5 (fallback)" in page
    assert "an aggregator &lt;sees&gt; each request" in page
    assert "<sees>" not in page


def test_the_blocked_page_lists_the_routes_too() -> None:
    page = render_gate_page(_report(CheckOutcome.FAIL))

    assert "ProPulse cannot start yet" in page
    assert "SCORER → openrouter · openai/gpt-oss-120b" in page


def test_with_no_route_both_pages_say_everything_runs_locally() -> None:
    for outcome in (CheckOutcome.PASS, CheckOutcome.FAIL):
        page = render_gate_page(_report(outcome, ()))
        assert "none — everything runs locally" in page


def test_green_ignores_the_routes() -> None:
    assert _report(CheckOutcome.PASS).green
    assert _report(CheckOutcome.PASS, ()).green
    assert not _report(CheckOutcome.FAIL).green


def test_the_api_returns_the_routes() -> None:
    report = _report(CheckOutcome.PASS)

    data = TestClient(create_app(lambda: report)).get("/api/gate").json()["data"]

    assert data == report_data(report)
    assert [route["endpoint"] for route in data["hosted"]] == ["openrouter", None]
    assert data["hosted"][1]["fallback"] is True


def test_the_projection_lines_are_ascii_and_escape_the_note() -> None:
    lines = render_hosted_lines(ROUTES)

    assert lines == [
        "Roles that leave the machine:",
        "  SCORER -> openrouter | openai/gpt-oss-120b | an aggregator <sees> each request",
        "  JUDGE -> anthropic | claude-opus-5 (fallback) | commercial terms \\xe9",
    ]
    assert render_hosted_lines(()) == [
        "Roles that leave the machine: none - everything runs locally"
    ]
    assert all(line.isascii() for line in lines)


def test_a_note_cannot_break_its_line() -> None:
    route = ROUTES[0].model_copy(update={"data_policy": "one\nfake line"})

    [_, line] = render_hosted_lines((route,))

    assert "\n" not in line
    assert "one\\nfake line" in line


def test_the_gate_report_ends_with_the_routes() -> None:
    stream = io.StringIO()

    assert write_gate_report(_report(CheckOutcome.PASS), stream=stream)

    lines = stream.getvalue().splitlines()
    assert lines[:3] == [f"{item.value}: pass - ok" for item in Precondition]
    assert lines[3:] == render_hosted_lines(ROUTES)


def test_the_start_list_is_written_to_the_stream() -> None:
    stream = io.StringIO()

    assert write_hosted_routes((), stream=stream)
    assert stream.getvalue() == "Roles that leave the machine: none - everything runs locally\n"
