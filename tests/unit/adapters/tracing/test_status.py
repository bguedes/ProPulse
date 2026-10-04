"""Story 4.9: a span that ended on an exception is exported in error, whatever the SDK set first.

The last test is a canary on the upstream defect the fix works around.
"""

import langsmith
from langsmith import Client
from langsmith.run_trees import RunTree
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from propulse.adapters.tracing.status import (
    MAX_DESCRIPTION,
    describe,
    with_error_status,
    with_error_statuses,
)

SDK_ERROR = "NodeDropped('timeout')Traceback (most recent call last):\n  File \"graph.py\", line 1"


def _span(status: StatusCode, *messages: str, after: str | None = None) -> ReadableSpan:
    events = [
        Event("exception", {"exception.message": message, "exception.type": "NodeDropped"})
        for message in messages
    ]
    if after is not None:
        events.append(Event(after))
    return ReadableSpan(
        name="ats",
        attributes={"langsmith.span.kind": "chain"},
        events=events,
        status=Status(status),
        start_time=1,
        end_time=2,
    )


def test_an_ok_span_holding_an_exception_is_copied_in_error_named_by_the_repr() -> None:
    span = _span(StatusCode.OK, SDK_ERROR)

    fixed = with_error_status(span)

    assert fixed is not span
    assert fixed.status.status_code is StatusCode.ERROR
    assert fixed.status.description == "NodeDropped('timeout')"
    assert (fixed.name, fixed.start_time, fixed.end_time) == ("ats", 1, 2)
    assert fixed.events == span.events and fixed.attributes == span.attributes
    assert span.status.status_code is StatusCode.OK  # the original is left as it was


def test_a_span_without_an_exception_or_already_in_error_passes_through() -> None:
    clean = _span(StatusCode.OK)
    failed = _span(StatusCode.ERROR, SDK_ERROR)

    assert with_error_statuses([clean, failed]) == [clean, failed]


def test_the_description_is_the_repr_only_and_bounded() -> None:
    assert describe(SDK_ERROR) == "NodeDropped('timeout')"
    assert len(describe("x" * (MAX_DESCRIPTION * 2))) == MAX_DESCRIPTION


def test_an_empty_message_falls_back_to_the_exception_type() -> None:
    fixed = with_error_status(_span(StatusCode.UNSET, " "))

    assert fixed.status.status_code is StatusCode.ERROR
    assert fixed.status.description == "NodeDropped"


def test_the_description_comes_from_the_last_exception() -> None:
    fixed = with_error_status(_span(StatusCode.OK, "First('a')", "Last('b')"))

    assert fixed.status.description == "Last('b')"


def test_a_span_that_recorded_a_handled_exception_and_went_on_is_left_ok() -> None:
    handled = _span(StatusCode.OK, "Retried('x')", after="retry.succeeded")

    assert with_error_status(handled) is handled


def test_canary_the_sdk_still_loses_a_long_runs_error_status() -> None:
    """Upstream defect (langsmith 0.14.4): a run posted, then patched with an error, stays OK.

    When this fails, the SDK keeps the error status itself: remove
    ``propulse/adapters/tracing/status.py`` and its use in ``otel.py``, as ADR-0011 says.
    """
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))  # no status fix on this path
    client = Client(
        api_url="http://localhost:9/otel",
        api_key=None,
        tracing_mode="otel",
        otel_tracer_provider=provider,
        info={},
    )
    try:
        run = RunTree(name="long", run_type="chain", client=client, inputs={})
        run.post()
        client.flush()  # opened in one batch, so the span starts OK
        run.end(error="Boom('x')")
        run.patch()
        client.flush()
        provider.force_flush()
    finally:
        client.close(timeout=0)
        provider.shutdown()

    [span] = exporter.get_finished_spans()
    assert [event.name for event in span.events] == ["exception"]
    assert span.status.status_code is StatusCode.OK, (
        f"langsmith {langsmith.__version__} now keeps the error status: remove the workaround "
        "in propulse/adapters/tracing/status.py (ADR-0011)"
    )
