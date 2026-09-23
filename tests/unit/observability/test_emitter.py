"""One emit call: one stdout JSON line, then one hand-off to the sink; sink failures stay inside."""

import json
import sys
import threading
from datetime import UTC, datetime
from typing import Any

import pytest

from propulse import observability
from propulse.domain import ids
from propulse.domain.components import Component
from propulse.observability import AuditEntry
from propulse.observability.emitter import AUDIT_WRITE_FAILED
from propulse.ports.errors import StoreError

RUN_KEY = "0123456789abcdef"
FIXED = datetime(2026, 9, 23, 8, 15, 30, 123456, tzinfo=UTC)
SECRET_SQL = "INSERT INTO audit_log (id, detail) VALUES ('Senior Data Architect at Acme')"


class RecordingSink:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class FailingSink:
    """Raises a store error whose cause carries SQL and row data, as a real one can."""

    def __init__(self) -> None:
        self.calls = 0

    def record(self, entry: AuditEntry) -> None:
        self.calls += 1
        try:
            raise RuntimeError(SECRET_SQL)
        except RuntimeError as cause:
            raise StoreError(f"the store failed: {SECRET_SQL}") from cause


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    out = capsys.readouterr().out
    assert out.endswith("\n") or out == ""
    return [json.loads(line) for line in out.splitlines()]


def test_without_a_sink_emit_writes_one_stdout_line(capsys: pytest.CaptureFixture[str]) -> None:
    entry = observability.emit("stage.completed", component=Component.SCORER, payload={"n": 3})

    [line] = _lines(capsys)
    assert line == json.loads(entry.stdout_line())
    assert line["event"] == "stage.completed"
    assert line["component"] == "scorer"
    assert line["level"] == "info"
    assert line["actor"] == "system"
    assert line["payload"] == {"n": 3}


def test_one_call_writes_one_line_and_hands_one_entry_to_the_sink(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = RecordingSink()
    observability.configure(sink)

    entry = observability.emit(
        "stage.completed", component=Component.SCORER, run_key=RUN_KEY, payload={"n": 3}
    )

    [line] = _lines(capsys)
    assert sink.entries == [entry]
    assert line["id"] == str(entry.id)
    assert line["timestamp"] == entry.timestamp
    assert line["run_key"] == RUN_KEY


def test_detail_reaches_the_sink_but_never_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    sink = RecordingSink()
    observability.configure(sink)

    observability.emit(
        "offer.scored",
        component=Component.SCORER,
        detail={"summary": "Senior Data Architect at Acme"},
    )

    out = capsys.readouterr().out
    assert "Senior Data Architect" not in out
    assert "detail" not in json.loads(out)
    [entry] = sink.entries
    assert entry.detail == {"summary": "Senior Data Architect at Acme"}


@pytest.mark.parametrize("payload", [{"summary": "x" * 201}, {"nested": {"a": 1}}])
def test_an_invalid_payload_raises_and_writes_nothing(
    capsys: pytest.CaptureFixture[str], payload: dict[str, Any]
) -> None:
    sink = RecordingSink()
    observability.configure(sink)

    with pytest.raises(ValueError):
        observability.emit("stage.completed", component=Component.SCORER, payload=payload)

    assert capsys.readouterr().out == ""
    assert sink.entries == []


def test_an_unknown_component_fails_validation_at_runtime(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(ValueError):
        observability.emit("stage.completed", component="parser")  # type: ignore[arg-type]

    assert capsys.readouterr().out == ""


def test_a_sink_failure_is_reported_by_type_name_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = FailingSink()
    observability.configure(sink)

    entry = observability.emit("stage.failed", component=Component.JUDGE, level="error")

    out = capsys.readouterr().out
    original, failure = (json.loads(line) for line in out.splitlines())
    assert sink.calls == 1
    assert original["id"] == str(entry.id)
    assert failure["event"] == AUDIT_WRITE_FAILED
    assert failure["component"] == "judge"
    assert failure["level"] == "error"
    assert failure["payload"] == {"error_type": "StoreError"}
    assert failure["id"] != original["id"]
    assert "INSERT" not in out
    assert "Senior Data Architect" not in out
    assert "RuntimeError" not in out


def test_the_injected_clock_sets_the_timestamp_and_the_id_time(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ids, "_SEQUENCE", ids._Sequence())  # no earlier id to stay above
    observability.configure(None, clock=lambda: FIXED)

    entry = observability.emit("stage.started", component=Component.WATCHER)

    assert entry.timestamp == "2026-09-23T08:15:30.123Z"
    assert entry.id.int >> 80 == int(FIXED.timestamp() * 1000)
    assert _lines(capsys)[0]["timestamp"] == entry.timestamp


def test_a_naive_clock_is_a_caller_error(capsys: pytest.CaptureFixture[str]) -> None:
    observability.configure(None, clock=lambda: datetime(2026, 9, 23))  # noqa: DTZ001

    with pytest.raises(ValueError):
        observability.emit("stage.started", component=Component.WATCHER)

    assert capsys.readouterr().out == ""


def test_configure_none_stops_handing_entries_to_the_sink(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = RecordingSink()
    observability.configure(sink)
    observability.emit("stage.started", component=Component.API)
    observability.configure(None)

    observability.emit("stage.completed", component=Component.API)

    assert len(sink.entries) == 1
    assert len(_lines(capsys)) == 2


def test_every_optional_field_reaches_the_line(capsys: pytest.CaptureFixture[str]) -> None:
    entry = observability.emit(
        "llm.called",
        component=Component.GATEWAY,
        level="debug",
        actor="bruno",
        run_key=RUN_KEY,
        input_hash=RUN_KEY,
        output_hash="fedcba9876543210",
        status="ok",
        duration_ms=12,
        cost_micro_eur=340,
        provider="anthropic",
        model="claude",
    )

    [line] = _lines(capsys)
    assert line == json.loads(entry.stdout_line())
    assert line["actor"] == "bruno"
    assert line["cost_micro_eur"] == 340


def test_configure_keeps_an_injected_clock_unless_one_is_passed(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ids, "_SEQUENCE", ids._Sequence())
    observability.configure(None, clock=lambda: FIXED)

    observability.configure(RecordingSink())
    kept = observability.emit("stage.started", component=Component.API)
    observability.configure(None, clock=observability.system_clock)
    restored = observability.emit("stage.started", component=Component.API)

    assert kept.timestamp == "2026-09-23T08:15:30.123Z"
    assert restored.timestamp != kept.timestamp


class RaisingStdout:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def write(self, text: str) -> int:
        raise self.error

    def flush(self) -> None:
        raise self.error


@pytest.mark.parametrize(
    "stdout",
    [
        RaisingStdout(UnicodeEncodeError("cp1252", "\u2192", 0, 1, "unmappable")),
        RaisingStdout(BrokenPipeError()),
        RaisingStdout(ValueError("I/O operation on closed file")),
        None,
    ],
    ids=["unencodable", "broken-pipe", "closed", "none"],
)
def test_a_failing_stdout_never_reaches_the_caller_and_the_sink_still_records(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, stdout: object
) -> None:
    sink = RecordingSink()
    observability.configure(sink)
    monkeypatch.setattr(sys, "stdout", stdout)

    entry = observability.emit("stage.completed", component=Component.SCORER)

    assert sink.entries == [entry]
    assert "could not be written to stdout" in capsys.readouterr().err


def test_a_failing_stdout_and_a_failing_sink_still_never_raise(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    observability.configure(FailingSink())
    monkeypatch.setattr(sys, "stdout", RaisingStdout(BrokenPipeError()))

    observability.emit("stage.failed", component=Component.JUDGE, level="error")

    err = capsys.readouterr().err
    assert err.count("could not be written to stdout") == 2
    assert "INSERT" not in err


def test_a_lone_surrogate_is_escaped_on_stdout_and_still_recorded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = RecordingSink()
    observability.configure(sink)

    entry = observability.emit(
        "stage.completed", component=Component.SCORER, payload={"s": "caf\u00e9 \ud800"}
    )

    out = capsys.readouterr().out
    assert out.isascii()
    assert json.loads(out)["payload"] == {"s": "caf\u00e9 \ud800"}
    assert sink.entries == [entry]


def test_report_lost_audit_rows_writes_one_stdout_line_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = RecordingSink()
    observability.configure(sink)

    observability.report_lost_audit_rows(StoreError(SECRET_SQL), 3)

    [line] = _lines(capsys)
    assert line["event"] == AUDIT_WRITE_FAILED
    assert line["component"] == "store"
    assert line["level"] == "error"
    assert line["payload"] == {"error_type": "StoreError", "lost_count": 3}
    assert sink.entries == []


def test_report_lost_audit_rows_survives_a_broken_clock(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def broken_clock() -> datetime:
        raise RuntimeError(SECRET_SQL)

    observability.configure(None, clock=broken_clock)

    observability.report_lost_audit_rows(StoreError(SECRET_SQL), 1)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert AUDIT_WRITE_FAILED in captured.err
    assert "INSERT" not in captured.err


def test_describe_error_names_the_class_only() -> None:
    error = StoreError(SECRET_SQL)

    assert observability.describe_error(error) == {"error_type": "StoreError"}


def test_concurrent_emits_never_interleave_lines(capsys: pytest.CaptureFixture[str]) -> None:
    sink = RecordingSink()
    observability.configure(sink)

    def worker(index: int) -> None:
        for step in range(50):
            observability.emit(
                "stage.completed", component=Component.ENSEMBLE, payload={"i": index, "s": step}
            )

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    lines = _lines(capsys)
    assert len(lines) == 400
    assert {line["id"] for line in lines} == {str(entry.id) for entry in sink.entries}
