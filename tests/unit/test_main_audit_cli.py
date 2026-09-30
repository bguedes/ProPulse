"""``propulse.main audit``: a read-only query command; and retention at boot."""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from propulse import main as entry
from propulse import observability
from propulse.adapters.store import (
    AuditArchiveRow,
    AuditLogRow,
    StoreAuditSink,
    StoreSessions,
    build_engine,
    retention,
)
from propulse.config.settings import DB_FILE_NAME
from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.observability import AuditEntry, format_timestamp, render_json, render_line
from tests.fixtures.boot import VALID_KEY
from tests.integration.store.support import aged_entry, insert_aged

REPO_ROOT = Path(__file__).resolve().parents[2]
OTHER_KEY = "fedcba9876543210" * 4
O1 = UUID("0192f0c4-8a1e-7cc0-9d2a-3f4b5c6d7e81")
O2 = UUID("0192f0c4-8a1e-7cc0-9d2a-3f4b5c6d7e82")
REMEDY_LINE = f"{entry.REMEDY}\n"
KEY_REJECTED_LINE = f"{entry.KEY_REJECTED_REMEDY}\n"
DATA_DIR_LINE = f"{entry.DATA_DIR_REMEDY}\n"
NO_STORE_LINE = f"{entry.NO_STORE_REMEDY}\n"
NOT_MIGRATED_LINE = f"{entry.NOT_MIGRATED_REMEDY}\n"
SUBPROCESS_TIMEOUT_SECONDS = 60
BOOT = -1  # stands for the boot's own two entries in expected index lists
BOOT_EVENTS = ["store.migrated", "app.gate_evaluated"]


def _never_serve(app: object) -> None:
    return None


def _env(monkeypatch: pytest.MonkeyPatch, data_dir: Path, key: str = VALID_KEY) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", key)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(data_dir))


def _with_engine(data_dir: Path, action: Callable[[Engine], Any]) -> Any:  # noqa: ANN401
    engine = build_engine(data_dir / DB_FILE_NAME, VALID_KEY)
    try:
        return action(engine)
    finally:
        engine.dispose()


def _record(data_dir: Path, *entries: AuditEntry) -> None:
    def write(engine: Engine) -> None:
        sink = StoreAuditSink(StoreSessions(engine))
        for item in entries:
            sink.record(item)

    _with_engine(data_dir, write)


def _entry(day: int, component: Component, offer: UUID | None, **fields: object) -> AuditEntry:
    return AuditEntry.model_validate(
        {
            "id": uuid7(),
            "timestamp": format_timestamp(datetime(2026, 9, day, 12, tzinfo=UTC)),
            "component": component,
            "level": "info",
            "event": "stage.completed",
            "actor": "system",
            "offer_id": offer,
            **fields,
        }
    )


@pytest.fixture
def booted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> Path:
    """A migrated data directory, after one clean boot whose output is discarded."""
    _env(monkeypatch, tmp_path)
    assert entry.main(_never_serve) == entry.EXIT_OK
    capsys.readouterr()
    return tmp_path


@pytest.fixture
def seeded(booted: Path) -> list[AuditEntry]:
    """Scorer, watcher and judge entries about two offers over three days; oldest first."""
    entries = [
        _entry(1, Component.SCORER, O1, status="ok", payload={"score": 91}, detail={"why": "x"}),
        _entry(1, Component.WATCHER, O2),
        _entry(2, Component.SCORER, O2),
        _entry(2, Component.JUDGE, O1, detail={"rationale": "fits"}),
        _entry(3, Component.SCORER, O1),
    ]
    _record(booted, *reversed(entries))
    return entries


def _audit(*args: str) -> int:
    return entry.main(_never_serve, argv=["audit", *args])


def _report(captured: str) -> tuple[list[str], str]:
    *lines, count = captured.splitlines()
    return lines, count


# --------------------------------------------------------------------------- the report


def test_the_filter_combination_prints_only_matching_rows(
    seeded: list[AuditEntry], capsys: pytest.CaptureFixture[str]
) -> None:
    code = _audit(
        "--component",
        "scorer",
        "--since",
        "2026-09-01",
        "--until",
        "2026-09-03",
        "--offer",
        str(O1),
    )

    assert code == entry.EXIT_OK
    captured = capsys.readouterr()
    assert captured.out.splitlines() == [render_line(seeded[0]), "1 entries"]
    assert captured.err == ""


def test_no_filter_prints_everything_in_chronological_order(
    booted: Path, seeded: list[AuditEntry], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _audit() == entry.EXIT_OK

    lines, count = _report(capsys.readouterr().out)
    assert lines[:-2] == [render_line(item) for item in seeded]
    assert [line.split(" ")[3] for line in lines[-2:]] == BOOT_EVENTS  # the boot's, stamped now
    assert [line.split(" ")[0] for line in lines] == sorted(line.split(" ")[0] for line in lines)
    assert count == "7 entries"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("--component", "scorer"), [0, 2, 4]),
        (("--since", "2026-09-02"), [2, 3, 4, BOOT]),
        (("--until", "2026-09-02"), [0, 1]),
        (("--offer", str(O2)), [1, 2]),
        (("--since", "2026-09-02T12:00:00.000Z", "--until", "2026-09-02T12:00:00.001Z"), [2, 3]),
        (("--since", "2026-09-02T14:00:00+02:00", "--until", "2026-09-03"), [2, 3]),
    ],
    ids=["component", "since", "until", "offer", "iso-datetime", "offset"],
)
def test_each_filter_alone_prints_its_subset(
    seeded: list[AuditEntry],
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
    expected: list[int],
) -> None:
    assert _audit(*args) == entry.EXIT_OK

    lines, count = _report(capsys.readouterr().out)
    seeded_lines = [render_line(seeded[index]) for index in expected if index != BOOT]
    assert lines[: len(seeded_lines)] == seeded_lines
    boot_lines = len(BOOT_EVENTS) if BOOT in expected else 0
    if boot_lines:  # the boot's own entries, stamped now, come last
        assert [line.split(" ")[3] for line in lines[-boot_lines:]] == BOOT_EVENTS
    assert count == f"{len(seeded_lines) + boot_lines} entries" == f"{len(lines)} entries"


def test_filters_that_match_nothing_print_zero_entries(
    seeded: list[AuditEntry], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _audit("--component", "gateway") == entry.EXIT_OK

    captured = capsys.readouterr()
    assert captured.out == "0 entries\n"
    assert captured.err == ""


def test_json_prints_one_full_entry_per_line_with_detail(
    seeded: list[AuditEntry], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _audit("--component", "scorer", "--json") == entry.EXIT_OK

    lines, count = _report(capsys.readouterr().out)
    assert lines == [render_json(seeded[index]) for index in (0, 2, 4)]
    assert [AuditEntry.model_validate_json(line) for line in lines] == [
        seeded[0],
        seeded[2],
        seeded[4],
    ]
    assert json.loads(lines[0])["detail"] == {"why": "x"}
    assert count == "3 entries"


# --------------------------------------------------------------------------- read-only


def test_audit_never_migrates_compacts_configures_or_emits(
    booted: Path,
    seeded: list[AuditEntry],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the audit command must not do this")

    monkeypatch.setattr(entry, "run_migrations", forbidden)
    monkeypatch.setattr(entry, "compact_audit_log", forbidden)
    monkeypatch.setattr(observability, "configure", forbidden)
    monkeypatch.setattr(observability, "emit", forbidden)
    _with_engine(booted, lambda engine: insert_aged(engine, days=91))  # old enough to compact
    before = _with_engine(booted, _row_ids)

    assert _audit() == entry.EXIT_OK

    lines, _ = _report(capsys.readouterr().out)
    assert all(not line.startswith("{") for line in lines)  # no emitted JSON line
    assert _with_engine(booted, _row_ids) == before
    assert _archives(booted) == []


def _row_ids(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(AuditLogRow.id).order_by(AuditLogRow.id)))


def test_audit_builds_a_read_only_engine(
    seeded: list[AuditEntry], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, object]] = []
    real_build = entry.build_engine

    def tracking_build(db_path: Path, key: str, **options: Any) -> Engine:  # noqa: ANN401
        calls.append(options)
        return real_build(db_path, key, **options)

    monkeypatch.setattr(entry, "build_engine", tracking_build)

    assert _audit() == entry.EXIT_OK

    assert calls == [{"read_only": True}]


# --------------------------------------------------------------------------- bad arguments


@pytest.mark.parametrize(
    "args",
    [
        ("--component", "nobody"),
        ("--since", "yesterday"),
        ("--until", "2026-13-01"),
        ("--since", "2026-09-02", "--until", "2026-09-02"),
        ("--since", "2026-09-03", "--until", "2026-09-02"),
        ("--offer", "not-a-uuid"),
        ("--unknown",),
    ],
    ids=["component", "since", "until", "since-equals-until", "since-after-until", "offer", "flag"],
)
def test_bad_arguments_are_a_usage_error_and_open_no_store(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
) -> None:
    _env(monkeypatch, tmp_path)

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("no store may be opened on a usage error")

    monkeypatch.setattr(entry, "build_engine", forbidden)
    monkeypatch.setattr(entry, "load_settings", forbidden)

    with pytest.raises(SystemExit) as raised:
        _audit(*args)

    assert raised.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("usage: ")
    assert "Traceback" not in captured.err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "value",
    [
        "0001-01-01T00:00:00+01:00",
        "9999-12-31T23:59:59.9995",
        "0999-01-01",
        "1000-01-01T00:30+01:00",
    ],
    ids=["utc-underflow", "rounding-overflow", "year-999", "utc-year-999"],
)
def test_out_of_range_dates_are_a_usage_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    _env(monkeypatch, tmp_path)

    with pytest.raises(SystemExit) as raised:
        _audit("--since", value)

    assert raised.value.code == 2
    err = capsys.readouterr().err
    assert entry.OUT_OF_RANGE in err
    assert "Traceback" not in err
    assert list(tmp_path.iterdir()) == []


def test_the_range_edges_are_accepted() -> None:
    assert entry.parse_moment("1000-01-01") == datetime(1000, 1, 1, tzinfo=UTC)
    assert entry.parse_moment("9999-12-31T23:59:59") == datetime(
        9999, 12, 31, 23, 59, 59, tzinfo=UTC
    )


def test_since_before_until_has_its_own_usage_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)

    with pytest.raises(SystemExit):
        _audit("--since", "2026-09-03", "--until", "2026-09-02")

    assert entry.SINCE_BEFORE_UNTIL_USAGE in capsys.readouterr().err


def test_any_other_invalid_criteria_get_the_generic_usage_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Other(BaseModel):
        number: int

    def invalid(**fields: object) -> BaseModel:
        return Other.model_validate({"number": "not a number"})

    _env(monkeypatch, tmp_path)
    monkeypatch.setattr(entry, "AuditCriteria", invalid)

    with pytest.raises(SystemExit) as raised:
        _audit("--component", "scorer")

    assert raised.value.code == 2
    err = capsys.readouterr().err
    assert entry.INVALID_CRITERIA in err
    assert entry.SINCE_BEFORE_UNTIL_USAGE not in err


def test_parse_moment_reads_dates_as_midnight_utc() -> None:
    assert entry.parse_moment("2026-09-23") == datetime(2026, 9, 23, tzinfo=UTC)
    assert entry.parse_moment("2026-09-23T10:00:00Z") == datetime(2026, 9, 23, 10, tzinfo=UTC)
    assert entry.parse_moment("2026-09-23T10:00:00") == datetime(2026, 9, 23, 10, tzinfo=UTC)


# --------------------------------------------------------------------------- gate and store errors


def test_a_missing_key_exits_1_with_the_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)

    assert _audit() == entry.EXIT_NO_KEY

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", REMEDY_LINE)


def test_a_wrong_key_exits_2_with_the_key_remedy(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, booted, OTHER_KEY)

    assert _audit() == entry.EXIT_KEY_REJECTED

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", KEY_REJECTED_LINE)
    assert OTHER_KEY not in captured.err


@pytest.mark.parametrize("state", ["no-database", "no-directory"])
def test_a_missing_store_exits_3_and_creates_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    state: str,
) -> None:
    data_dir = tmp_path if state == "no-database" else tmp_path / "missing"
    _env(monkeypatch, data_dir)

    assert _audit() == entry.EXIT_STORE_UNUSABLE

    captured = capsys.readouterr()
    remedy = NO_STORE_LINE if state == "no-database" else DATA_DIR_LINE
    assert (captured.out, captured.err) == ("", remedy)
    assert str(tmp_path) not in captured.err
    assert list(tmp_path.iterdir()) == []


def test_an_unmigrated_database_exits_3_with_the_migration_remedy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    _with_engine(tmp_path, lambda engine: engine.connect().close())  # an empty keyed file

    assert _audit() == entry.EXIT_STORE_UNUSABLE

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", NOT_MIGRATED_LINE)


def test_an_empty_database_file_exits_3_and_stays_untouched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, tmp_path)
    (tmp_path / DB_FILE_NAME).write_bytes(b"")

    assert _audit() == entry.EXIT_STORE_UNUSABLE

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", NO_STORE_LINE)
    assert (tmp_path / DB_FILE_NAME).stat().st_size == 0
    assert [path.name for path in tmp_path.iterdir()] == [DB_FILE_NAME]


class _ClosedStdout:
    def write(self, text: str) -> int:
        raise ValueError("I/O operation on closed file")

    def flush(self) -> None:
        return None


def test_a_failing_stdout_exits_1_without_a_traceback(
    seeded: list[AuditEntry],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdout", _ClosedStdout())

    assert _audit() == entry.EXIT_OUTPUT_FAILED

    err = capsys.readouterr().err
    assert "(ValueError)" in err
    assert "Traceback" not in err


def test_the_audit_process_exits_2_on_bad_arguments(tmp_path: Path) -> None:
    env = {name: value for name, value in os.environ.items() if not name.startswith("PROPULSE_")}
    env["PYTHONPATH"] = str(REPO_ROOT)

    completed = subprocess.run(
        [sys.executable, "-m", "propulse.main", "audit", "--component", "nobody"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert "usage: " in completed.stderr
    assert "Traceback" not in completed.stderr


def test_the_audit_process_prints_the_report(booted: Path, seeded: list[AuditEntry]) -> None:
    env = {name: value for name, value in os.environ.items() if not name.startswith("PROPULSE_")}
    env |= {
        "PYTHONPATH": str(REPO_ROOT),
        "PROPULSE_DB_KEY": VALID_KEY,
        "PROPULSE_DATA_DIR": str(booted),
    }

    completed = subprocess.run(
        [sys.executable, "-m", "propulse.main", "audit", "--offer", str(O1)],
        cwd=booted,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode == 0
    assert completed.stdout.splitlines() == [
        *(render_line(seeded[index]) for index in (0, 3, 4)),
        "3 entries",
    ]
    assert completed.stderr == ""
    assert VALID_KEY not in completed.stdout


# --------------------------------------------------------------------------- retention at boot


def _archives(data_dir: Path) -> list[AuditArchiveRow]:
    def read(engine: Engine) -> list[AuditArchiveRow]:
        with Session(engine) as session:
            return list(session.scalars(select(AuditArchiveRow)))

    result: list[AuditArchiveRow] = _with_engine(data_dir, read)
    return result


def _stdout_events(captured: str) -> list[dict[str, Any]]:
    """The store's boot events on stdout; the closing ``app.gate_evaluated`` is checked apart."""
    # every start also lists the roles that leave the machine, as plain lines (story 2.12)
    events = [json.loads(line) for line in captured.splitlines() if line.startswith("{")]
    if events and events[-1]["event"] == entry.GATE_EVENT:
        assert events[-1]["component"] == "api"
        return events[:-1]
    return events


def test_boot_compacts_old_rows_and_records_it_after_the_migration(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = _with_engine(booted, lambda engine: insert_aged(engine, days=91))
    young = _with_engine(booted, lambda engine: insert_aged(engine, days=89))

    assert entry.main(_never_serve) == entry.EXIT_OK

    migrated, compacted = _stdout_events(capsys.readouterr().out)
    assert migrated["event"] == entry.MIGRATED_EVENT
    assert compacted["event"] == entry.COMPACTED_EVENT == "store.audit_compacted"
    assert compacted["component"] == "store"
    [archive] = _archives(booted)
    assert compacted["payload"] == {"row_count": 1, "archive_id": archive.id}
    remaining = _with_engine(booted, _row_ids)
    assert old not in remaining
    assert young in remaining
    assert compacted["id"] in remaining  # the compaction record itself is in the audit log


def test_a_second_boot_with_nothing_old_compacts_nothing(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _with_engine(booted, lambda engine: insert_aged(engine, days=91))
    assert entry.main(_never_serve) == entry.EXIT_OK
    capsys.readouterr()

    assert entry.main(_never_serve) == entry.EXIT_OK

    [line] = _stdout_events(capsys.readouterr().out)
    assert line["event"] == entry.MIGRATED_EVENT
    assert len(_archives(booted)) == 1


def test_a_boot_with_nothing_old_emits_no_compaction(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert entry.main(_never_serve) == entry.EXIT_OK

    [line] = _stdout_events(capsys.readouterr().out)
    assert line["event"] == entry.MIGRATED_EVENT
    assert _archives(booted) == []


def test_a_failed_retention_is_recorded_changes_nothing_and_still_serves(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = _with_engine(booted, lambda engine: insert_aged(engine, days=91))
    monkeypatch.setattr(retention, "encode_rows", lambda rows: None)  # the archive insert fails
    waited: list[bool] = []

    assert entry.main(lambda app: waited.append(True)) == entry.EXIT_OK

    captured = capsys.readouterr()
    assert captured.err == ""
    assert waited == [True]
    assert old in _with_engine(booted, _row_ids)
    assert _archives(booted) == []
    [migrated, failed] = _stdout_events(captured.out)
    assert migrated["event"] == entry.MIGRATED_EVENT
    assert failed["event"] == entry.COMPACTION_FAILED_EVENT == "store.audit_compaction_failed"
    assert (failed["component"], failed["level"]) == ("store", "error")
    assert failed["payload"] == {"error_type": "StoreError"}
    assert failed["id"] in _with_engine(booted, _row_ids)  # recorded while the sink was wired


def test_any_retention_failure_is_recorded_by_type_and_the_next_boot_retries(
    booted: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old = _with_engine(booted, lambda engine: insert_aged(engine, days=91))

    def broken(sessions: object) -> None:
        raise RuntimeError("Senior Data Architect at Acme")

    with monkeypatch.context() as patched:
        patched.setattr(entry, "compact_audit_log", broken)
        assert entry.main(_never_serve) == entry.EXIT_OK
    captured = capsys.readouterr()
    [_, failed] = _stdout_events(captured.out)
    assert failed["event"] == entry.COMPACTION_FAILED_EVENT
    assert failed["payload"] == {"error_type": "RuntimeError"}
    assert "Senior Data Architect" not in captured.out + captured.err

    assert entry.main(_never_serve) == entry.EXIT_OK  # the next boot compacts

    assert old not in _with_engine(booted, _row_ids)
    assert len(_archives(booted)) == 1


def test_the_compaction_payload_carries_no_content(
    booted: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = aged_entry(91, detail={"rationale": "Senior Data Architect at Acme"})
    _with_engine(booted, lambda engine: insert_aged(engine, 91, secret))

    assert entry.main(_never_serve) == entry.EXIT_OK

    out = capsys.readouterr().out
    assert "Senior Data Architect" not in out
    assert str(secret.id) not in out
