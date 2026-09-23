"""The audit projection: renders queried entries and writes the report to stdout.

This module owns the report's rendering and its stdout write, so stdout stays inside the
observability ring. Two formats:

- the default human line: timestamp, component, level, event, actor, offer id or ``-``,
  status or ``-``, then the compact ``payload`` JSON;
- ``--json``: one full entry per line, ``detail`` included.

Either way the last line is ``N entries``. Every line is ASCII-only, and a text field that
could break the line (whitespace, control or non-ASCII characters) is rendered as a JSON
string, so one entry is always one line.
"""

import json
import os
import re
import sys
from collections.abc import Sequence
from typing import Final, TextIO

from propulse.observability.envelope import AuditEntry

MISSING: Final = "-"
COUNT_SUFFIX: Final = "entries"
REPORT_FAILED: Final = "observability: the audit report could not be written to stdout"
_SEPARATORS: Final = (",", ":")
_BARE_TOKEN: Final = re.compile(r"[\x21-\x7e]+")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=_SEPARATORS)


def _token(value: str | None) -> str:
    """Render one text field as a single, ASCII-only token; ``-`` when it is unset."""
    if value is None:
        return MISSING
    if value != MISSING and _BARE_TOKEN.fullmatch(value) is not None:
        return value
    return _json(value)


def render_line(entry: AuditEntry) -> str:
    """Render ``entry`` as one human-readable line, without ``detail``.

    Args:
        entry: The entry to render.

    Returns:
        The core fields separated by spaces, then the compact ``payload`` JSON.
    """
    fields = (
        entry.timestamp,
        entry.component.value,
        entry.level,
        _token(entry.event),
        entry.actor,
        MISSING if entry.offer_id is None else str(entry.offer_id),
        _token(entry.status),
    )
    payload = entry.model_dump(mode="json", include={"payload"})["payload"]
    return " ".join((*fields, _json(payload)))


def render_json(entry: AuditEntry) -> str:
    """Render ``entry`` as one full JSON object, ``detail`` included.

    Args:
        entry: The entry to render.

    Returns:
        One ASCII-only JSON line.
    """
    return _json(entry.model_dump(mode="json"))


def count_line(count: int) -> str:
    """Render the report's closing line, for example ``3 entries``."""
    return f"{count} {COUNT_SUFFIX}"


def render_report(entries: Sequence[AuditEntry], *, as_json: bool) -> list[str]:
    """Render every entry in the given order, then the count line.

    Args:
        entries: The entries, already in chronological order.
        as_json: Full JSON objects instead of human-readable lines.

    Returns:
        The report's lines, without newlines.
    """
    render = render_json if as_json else render_line
    return [*(render(entry) for entry in entries), count_line(len(entries))]


def write_report(
    entries: Sequence[AuditEntry], *, as_json: bool, stream: TextIO | None = None
) -> bool:
    """Write the report to stdout (or ``stream``).

    A failing stream is named on stderr by its error's type name only, never with a
    traceback, and reported through the return value. When the process's own stdout fails
    with an ``OSError`` (a broken pipe, typically), descriptor 1 is redirected to the null
    device so nothing more is reported at interpreter shutdown.

    Args:
        entries: The entries, already in chronological order.
        as_json: Full JSON objects instead of human-readable lines.
        stream: Where to write; the process's current ``sys.stdout`` by default.

    Returns:
        ``True`` when every line was written, ``False`` otherwise.
    """
    text = "".join(f"{line}\n" for line in render_report(entries, as_json=as_json))
    try:
        target = sys.stdout if stream is None else stream
        target.write(text)
        target.flush()
    except Exception as err:  # closed, None, broken pipe: never a traceback
        try:
            sys.stderr.write(f"{REPORT_FAILED} ({type(err).__name__})\n")
            sys.stderr.flush()
        except Exception:  # both output streams are gone: nothing is left to tell
            pass
        if stream is None and isinstance(err, OSError):  # BrokenPipeError included
            _silence_stdout()
        return False
    return True


def _silence_stdout() -> None:
    """Point file descriptor 1 at the null device after stdout broke.

    The text still buffered in ``sys.stdout`` is flushed again at interpreter shutdown; aimed
    at a broken pipe, that flush would print "Exception ignored" on stderr. This is the
    pattern the Python documentation gives for ``BrokenPipeError`` (``signal`` notes).
    """
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (OSError, ValueError, AttributeError):  # no real descriptor behind sys.stdout
        pass
