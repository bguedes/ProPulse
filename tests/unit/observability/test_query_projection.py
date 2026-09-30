"""The query criteria and the report projection: validation, rendering and the stdout write."""

import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.claims import ClaimKind, ClaimStatus
from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.domain.preconditions import CheckOutcome, CheckResult, Precondition
from propulse.observability import AuditCriteria, AuditEntry, render_json, render_line
from propulse.observability.projection import (
    count_line,
    render_claim,
    render_gate_line,
    render_report,
    write_report,
)

OFFER = UUID("0192f0c4-8a1e-7cc0-9d2a-3f4b5c6d7e8f")
D1 = datetime(2026, 9, 1, tzinfo=UTC)
D2 = datetime(2026, 9, 2, tzinfo=UTC)


def _entry(**fields: object) -> AuditEntry:
    defaults: dict[str, object] = {
        "id": uuid7(),
        "timestamp": "2026-09-23T08:15:30.123Z",
        "component": Component.SCORER,
        "level": "info",
        "event": "stage.completed",
        "actor": "system",
    }
    return AuditEntry.model_validate({**defaults, **fields})


# --------------------------------------------------------------------------- criteria


def test_empty_criteria_match_everything() -> None:
    criteria = AuditCriteria()

    assert (criteria.component, criteria.since, criteria.until, criteria.offer_id) == (
        None,
        None,
        None,
        None,
    )


def test_criteria_are_frozen() -> None:
    criteria = AuditCriteria(component=Component.SCORER)

    with pytest.raises(ValidationError):
        criteria.component = Component.JUDGE  # type: ignore[misc]


@pytest.mark.parametrize(("since", "until"), [(D2, D1), (D1, D1)], ids=["after", "equal"])
def test_since_must_come_before_until(since: datetime, until: datetime) -> None:
    with pytest.raises(ValidationError, match="since must come before until"):
        AuditCriteria(since=since, until=until)


def test_one_bound_alone_is_fine() -> None:
    assert AuditCriteria(since=D2).since == D2
    assert AuditCriteria(until=D1).until == D1


def test_naive_bounds_are_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        AuditCriteria(since=datetime(2026, 9, 1))


def test_bounds_are_converted_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))

    criteria = AuditCriteria(since=datetime(2026, 9, 1, 2, 0, tzinfo=plus_two))

    assert criteria.since == D1
    assert criteria.since is not None and criteria.since.tzinfo == UTC


def test_an_unknown_component_is_rejected() -> None:
    with pytest.raises(ValidationError):
        AuditCriteria.model_validate({"component": "nobody"})


def test_an_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        AuditCriteria.model_validate({"offer": str(OFFER)})


# --------------------------------------------------------------------------- rendering


def test_the_human_line_holds_the_core_fields_then_the_payload() -> None:
    entry = _entry(offer_id=OFFER, status="ok", payload={"score": 87, "tags": ["a", "b"]})

    line = render_line(entry)

    assert line == (
        f"2026-09-23T08:15:30.123Z scorer info stage.completed system {OFFER} ok "
        '{"score":87,"tags":["a","b"]}'
    )


def test_missing_offer_and_status_render_as_dashes() -> None:
    assert render_line(_entry()) == (
        "2026-09-23T08:15:30.123Z scorer info stage.completed system - - {}"
    )


@pytest.mark.parametrize(
    ("status", "rendered"),
    [("two words", '"two words"'), ("line\nbreak", '"line\\nbreak"'), ("-", '"-"'), ("", '""')],
    ids=["space", "newline", "dash", "empty"],
)
def test_a_status_that_could_break_the_line_is_quoted(status: str, rendered: str) -> None:
    line = render_line(_entry(status=status))

    assert "\n" not in line
    assert line.split(" ", 6)[6].startswith(f"{rendered} ")


def test_the_human_line_is_ascii_and_never_shows_detail() -> None:
    entry = _entry(status="déjà", payload={"k": "ü"}, detail={"secret": "rationale"})

    line = render_line(entry)

    assert line.isascii()
    assert "rationale" not in line


def test_the_json_line_is_the_full_entry_with_detail() -> None:
    entry = _entry(offer_id=OFFER, payload={"n": 1}, detail={"why": "über", "nested": [1]})

    line = render_json(entry)

    assert line.isascii()
    assert "\n" not in line
    assert json.loads(line)["detail"] == {"why": "über", "nested": [1]}
    assert AuditEntry.model_validate_json(line) == entry


def test_the_report_ends_with_the_count() -> None:
    entries = [_entry(), _entry()]

    lines = render_report(entries, as_json=False)

    assert lines == [render_line(entries[0]), render_line(entries[1]), "2 entries"]
    assert render_report(entries, as_json=True)[:2] == [render_json(entry) for entry in entries]


def test_an_empty_report_is_just_the_count() -> None:
    assert render_report([], as_json=False) == ["0 entries"]
    assert render_report([], as_json=True) == ["0 entries"]
    assert count_line(0) == "0 entries"


# --------------------------------------------------------------------------- the stdout write


def test_the_report_goes_to_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    entry = _entry()

    assert write_report([entry], as_json=False) is True

    captured = capsys.readouterr()
    assert captured.out == f"{render_line(entry)}\n1 entries\n"
    assert captured.err == ""


class _BrokenStream(io.StringIO):
    def write(self, text: str) -> int:
        raise BrokenPipeError("the reader went away")


def test_a_failing_stdout_is_named_on_stderr_without_a_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert write_report([_entry()], as_json=True, stream=_BrokenStream()) is False

    captured = capsys.readouterr()
    assert captured.err == (
        "observability: the audit report could not be written to stdout (BrokenPipeError)\n"
    )
    assert "Traceback" not in captured.err
    assert "the reader went away" not in captured.err


REPO_ROOT = Path(__file__).resolve().parents[3]
CLOSED_PIPE_SCRIPT = """
import os, sys
from propulse.observability import write_report
read_end, write_end = os.pipe()
os.close(read_end)
os.dup2(write_end, 1)
os.close(write_end)
sys.exit(0 if write_report([], as_json=False) is False else 5)
"""


def test_a_closed_pipe_leaves_nothing_on_stderr_at_exit() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", CLOSED_PIPE_SCRIPT],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert completed.returncode == 0
    [line] = completed.stderr.splitlines()
    assert line.startswith("observability: the audit report could not be written to stdout (")
    assert "Exception ignored" not in completed.stderr


def test_a_claim_line_keeps_french_spaces_and_escapes_a_backslash() -> None:
    claim = ClaimStatus(
        fingerprint="0123456789abcdef",
        kind=ClaimKind.BULLET,
        text="5\u00a0000\u202f€ C:\\new",
        required=False,
    )

    assert render_claim(claim) == "0123456789abcdef bullet - 5\u00a0000\u202f€ C:\\\\new"


def test_a_cleared_flag_matching_no_claim_prints_no_kind() -> None:
    claim = ClaimStatus(fingerprint="0123456789abcdef", kind=None, text="", required=False)

    assert render_claim(claim) == "0123456789abcdef - - "


def test_a_gate_line_tells_a_literal_backslash_n_from_a_newline() -> None:
    literal = CheckResult(
        precondition=Precondition.CV_LOCATION, outcome=CheckOutcome.PASS, resolved="a\\nb"
    )
    newline = literal.model_copy(update={"resolved": "a\nb"})

    assert render_gate_line(literal) == "cv_location: pass - a\\\\nb"
    assert render_gate_line(newline) == "cv_location: pass - a\\nb"
