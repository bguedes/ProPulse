"""Puts back the error status the LangSmith SDK loses on a long run's span (story 4.9).

In OpenTelemetry mode the SDK opens a run's span when the run starts and marks it ``OK`` then.
When the run ends in error, it records the exception on the span and asks for the ``ERROR``
status, but OpenTelemetry treats ``OK`` as final and ignores the request. A span whose start and
end are exported together (a short gateway call) is not affected; a long one is, such as an
Ensemble node dropped at its timeout, or the graph run around it. The trace viewer would then
show a failed run as a success.

The exporter therefore hands on a copy of each such span: same identity, timing, attributes and
events, with the ``ERROR`` status described by the head of its exception message (the
exception's repr, never the traceback; its type when the message is empty). Only a span whose
status is ``OK`` or unset and whose last event is the exception is changed: one that recorded a
handled exception and went on is passed through untouched. The description repeats what the
exception event already carries, nothing more.
"""

from collections.abc import Sequence
from typing import Final

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import Status, StatusCode

EXCEPTION_EVENT: Final = "exception"
MESSAGE_ATTRIBUTE: Final = "exception.message"
TYPE_ATTRIBUTE: Final = "exception.type"
TRACEBACK_MARK: Final = "Traceback (most recent call last)"
"""Where the SDK's error text turns from the exception's repr to its traceback."""
MAX_DESCRIPTION: Final = 200


def _final_exception(span: ReadableSpan) -> str | None:
    """What the span's last event says, when that event is an exception; else ``None``.

    The exception's message, or its type when the message is empty. A span whose last event is
    not an exception recorded a handled one and went on: it is left alone.
    """
    if not span.events or span.events[-1].name != EXCEPTION_EVENT:
        return None
    attributes = span.events[-1].attributes or {}
    message = str(attributes.get(MESSAGE_ATTRIBUTE) or "")
    return message if message.strip() else str(attributes.get(TYPE_ATTRIBUTE) or "")


def describe(message: str) -> str:
    """The exception's repr from the SDK's error text, without the traceback, shortened."""
    head = message.split(TRACEBACK_MARK, 1)[0].strip()
    return head[:MAX_DESCRIPTION]


def with_error_status(span: ReadableSpan) -> ReadableSpan:
    """``span``, or a copy with the ``ERROR`` status when it ended on an exception but is not one.

    Args:
        span: A finished span, as the exporter receives it.

    Returns:
        ``span`` itself when it is already in error or its last event is not an exception;
        otherwise a new span, identical but for its status, described by that exception.
    """
    if span.status.status_code is StatusCode.ERROR:
        return span
    message = _final_exception(span)
    if message is None:
        return span
    return ReadableSpan(
        name=span.name,
        context=span.context,
        parent=span.parent,
        resource=span.resource,
        attributes=span.attributes,
        events=span.events,
        links=span.links,
        kind=span.kind,
        status=Status(StatusCode.ERROR, describe(message)),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


def with_error_statuses(spans: Sequence[ReadableSpan]) -> list[ReadableSpan]:
    """Every span of ``spans``, through :func:`with_error_status`, in order."""
    return [with_error_status(span) for span in spans]
