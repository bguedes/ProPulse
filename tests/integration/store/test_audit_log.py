"""The audit_log table: one row per emit, rollback survival and database-level append-only."""

import json
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from propulse import observability
from propulse.adapters.store import (
    AuditLogRow,
    StoreAuditSink,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    RECENT_DELETE_REJECTED,
    REPLACE_REJECTED,
    TRIGGER_MESSAGES,
    UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.components import Component
from propulse.observability import AuditEntry
from propulse.observability.emitter import AUDIT_WRITE_FAILED
from propulse.ports.errors import AuditAppendOnlyViolation, StoreError
from tests.integration.store.support import Note, aged_entry, insert_aged, note_bodies

RUN_KEY = "0123456789abcdef"
ALL_TRIGGERS = {"audit_log_no_update", "audit_log_no_recent_delete", "audit_log_no_replace"}
DELETE_BY_ID = "DELETE FROM audit_log WHERE id = :id"
SUMMARY = "Senior Data Architect at Acme"
ROW_FIELDS = (
    "id",
    "timestamp",
    "component",
    "level",
    "event",
    "actor",
    "offer_id",
    "run_key",
    "input_hash",
    "output_hash",
    "status",
    "duration_ms",
    "cost_micro_eur",
    "provider",
    "model",
)


class _StageFailureError(Exception):
    """Raised inside a unit of work to force its rollback."""


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    Note.__table__.create(engine)  # type: ignore[attr-defined]  # a stand-in domain table
    return engine


@pytest.fixture
def store_sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def sink(store_sessions: StoreSessions) -> Iterator[StoreAuditSink]:
    built = StoreAuditSink(store_sessions)
    observability.configure(built)
    yield built
    observability.configure(None)


def _rows(engine: Engine) -> list[AuditLogRow]:
    with Session(engine) as session:
        return list(session.scalars(select(AuditLogRow).order_by(AuditLogRow.id)))


def _row_dict(row: AuditLogRow) -> dict[str, Any]:
    return {name: getattr(row, name) for name in ROW_FIELDS}


def _insert_aged(engine: Engine, days: int) -> str:
    """Insert one row, by raw SQL, as if SQLite had written it ``days`` ago; return its id."""
    return insert_aged(engine, days)


def _old_entry(days: int) -> AuditEntry:
    return aged_entry(days)


def test_one_call_writes_one_line_and_one_equal_row(
    migrated: Engine, sink: StoreAuditSink, capsys: pytest.CaptureFixture[str]
) -> None:
    offer = uuid.uuid4()

    entry = observability.emit(
        "stage.completed",
        component=Component.SCORER,
        run_key=RUN_KEY,
        offer_id=offer,
        duration_ms=41,
        payload={"n": 3},
    )

    [line] = capsys.readouterr().out.splitlines()
    public = json.loads(line)
    [row] = _rows(migrated)
    assert _row_dict(row) == {name: public[name] for name in ROW_FIELDS}
    assert row.id == str(entry.id)
    assert row.offer_id == str(offer)
    assert json.loads(row.payload) == public["payload"] == {"n": 3}
    assert row.detail is None


def test_every_optional_column_round_trips(
    migrated: Engine, sink: StoreAuditSink, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = observability.emit(
        "llm.called",
        component=Component.GATEWAY,
        level="debug",
        actor="bruno",
        offer_id=uuid.uuid4(),
        run_key=RUN_KEY,
        input_hash="00112233aabbccdd",
        output_hash="fedcba9876543210",
        status="ok",
        duration_ms=1234,
        cost_micro_eur=987654,
        provider="anthropic",
        model="claude",
        payload={"tokens": [12, 34]},
    )

    public = json.loads(capsys.readouterr().out)
    [row] = _rows(migrated)
    assert _row_dict(row) == {name: public[name] for name in ROW_FIELDS}
    assert all(value is not None for value in _row_dict(row).values())
    assert row.id == str(entry.id)
    assert json.loads(row.payload) == {"tokens": [12, 34]}
    assert row.inserted_at.endswith("Z")


def test_detail_is_in_the_row_and_absent_from_stdout_and_the_file(
    migrated: Engine, sink: StoreAuditSink, capsys: pytest.CaptureFixture[str], db_path: Path
) -> None:
    observability.emit("offer.scored", component=Component.SCORER, detail={"summary": SUMMARY})

    assert SUMMARY not in capsys.readouterr().out
    [row] = _rows(migrated)
    assert row.detail is not None
    assert json.loads(row.detail) == {"summary": SUMMARY}
    for path in db_path.parent.iterdir():
        assert SUMMARY.encode() not in path.read_bytes(), path.name


def test_a_failure_entry_survives_the_domain_rollback(
    migrated: Engine,
    store_sessions: StoreSessions,
    sink: StoreAuditSink,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(_StageFailureError), store_sessions.unit_of_work() as uow:
        uow.session.add(Note(body="domain row"))
        uow.session.flush()
        entry = observability.emit("stage.failed", component=Component.CV_ADAPTER, level="error")
        raise _StageFailureError

    assert note_bodies(migrated) == []
    assert [row.id for row in _rows(migrated)] == [str(entry.id)]
    assert AUDIT_WRITE_FAILED not in capsys.readouterr().out


def test_a_sink_failure_reports_only_the_error_type(
    make_engine: Callable[..., Engine], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unmigrated = make_engine(path=tmp_path / "unmigrated.db")  # no audit_log table: SQL fails
    observability.configure(StoreAuditSink(StoreSessions(unmigrated)))
    try:
        observability.emit("stage.completed", component=Component.STORE, payload={"n": 1})
    finally:
        observability.configure(None)

    out = capsys.readouterr().out
    original, failure = (json.loads(line) for line in out.splitlines())
    assert original["event"] == "stage.completed"
    assert failure["event"] == AUDIT_WRITE_FAILED
    assert failure["payload"] == {"error_type": "StoreUnavailable"}
    assert "INSERT" not in out
    assert "audit_log" not in out


def _assert_violation(raised: pytest.ExceptionInfo[AuditAppendOnlyViolation]) -> None:
    """The error is the exact subtype, names a trigger message and carries no SQL or data."""
    assert type(raised.value) is AuditAppendOnlyViolation
    assert str(raised.value) in TRIGGER_MESSAGES
    seen: set[int] = set()
    links: list[BaseException] = [raised.value]
    while links:  # the whole cause and context chain, not just the first link
        link = links.pop()
        if id(link) in seen:
            continue
        seen.add(id(link))
        assert not isinstance(link, SQLAlchemyError)
        assert str(link) in TRIGGER_MESSAGES
        links.extend(chained for chained in (link.__cause__, link.__context__) if chained)


def test_an_orm_update_through_the_domain_session_is_aborted(
    migrated: Engine, store_sessions: StoreSessions, sink: StoreAuditSink
) -> None:
    observability.emit("stage.completed", component=Component.SCORER)
    before = [_row_dict(row) for row in _rows(migrated)]

    with pytest.raises(AuditAppendOnlyViolation) as raised, store_sessions.unit_of_work() as uow:
        row = uow.session.scalars(select(AuditLogRow)).one()
        row.level = "error"
        uow.commit()

    _assert_violation(raised)
    assert str(raised.value) == UPDATE_REJECTED
    assert [_row_dict(row) for row in _rows(migrated)] == before


def test_an_orm_delete_of_a_recent_row_is_aborted(
    migrated: Engine, store_sessions: StoreSessions, sink: StoreAuditSink
) -> None:
    observability.emit("stage.completed", component=Component.SCORER)
    before = [_row_dict(row) for row in _rows(migrated)]

    with pytest.raises(AuditAppendOnlyViolation) as raised, store_sessions.unit_of_work() as uow:
        uow.session.delete(uow.session.scalars(select(AuditLogRow)).one())
        uow.commit()

    _assert_violation(raised)
    assert str(raised.value) == RECENT_DELETE_REJECTED
    assert [_row_dict(row) for row in _rows(migrated)] == before


def test_the_unit_of_work_stays_usable_after_a_violation(
    migrated: Engine, store_sessions: StoreSessions, sink: StoreAuditSink
) -> None:
    observability.emit("stage.completed", component=Component.SCORER)

    with store_sessions.unit_of_work() as uow:
        row = uow.session.scalars(select(AuditLogRow)).one()
        row.level = "error"
        with pytest.raises(AuditAppendOnlyViolation):
            uow.commit()
        uow.session.add(Note(body="after the violation"))
        uow.commit()

    assert note_bodies(migrated) == ["after the violation"]


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE audit_log SET level = 'error'", UPDATE_REJECTED),
        ("DELETE FROM audit_log", RECENT_DELETE_REJECTED),
        ("INSERT OR REPLACE INTO audit_log SELECT * FROM audit_log", REPLACE_REJECTED),
    ],
    ids=["update", "delete-recent", "replace"],
)
def test_raw_sql_through_the_domain_session_is_aborted(
    migrated: Engine,
    store_sessions: StoreSessions,
    sink: StoreAuditSink,
    statement: str,
    message: str,
) -> None:
    observability.emit("stage.completed", component=Component.SCORER)
    before = [_row_dict(row) for row in _rows(migrated)]

    with pytest.raises(AuditAppendOnlyViolation) as raised, store_sessions.unit_of_work() as uow:
        uow.session.execute(text(statement))
        uow.commit()

    _assert_violation(raised)
    assert str(raised.value) == message
    assert [_row_dict(row) for row in _rows(migrated)] == before


def test_an_unrelated_integrity_error_is_not_converted(
    migrated: Engine, store_sessions: StoreSessions
) -> None:
    with store_sessions.unit_of_work() as uow:
        uow.session.add(Note(id=1, body="first"))
        uow.commit()

    with pytest.raises(IntegrityError) as raised, store_sessions.unit_of_work() as uow:
        uow.session.execute(text("INSERT INTO note (id, body) VALUES (1, 'duplicate')"))

    assert not isinstance(raised.value, StoreError)
    assert note_bodies(migrated) == ["first"]


def test_a_row_older_than_90_days_may_be_deleted(
    migrated: Engine, store_sessions: StoreSessions, sink: StoreAuditSink
) -> None:
    old = _insert_aged(migrated, days=91)
    young = _insert_aged(migrated, days=89)

    with store_sessions.unit_of_work() as uow:
        uow.session.execute(text(DELETE_BY_ID), {"id": old})
        uow.commit()
    with pytest.raises(AuditAppendOnlyViolation), store_sessions.unit_of_work() as uow:
        uow.session.execute(text(DELETE_BY_ID), {"id": young})

    assert [row.id for row in _rows(migrated)] == [young]


def test_a_backdated_timestamp_does_not_make_a_fresh_row_deletable(
    migrated: Engine, store_sessions: StoreSessions, sink: StoreAuditSink
) -> None:
    backdated = _old_entry(days=365)
    sink.record(backdated)

    with pytest.raises(AuditAppendOnlyViolation), store_sessions.unit_of_work() as uow:
        uow.session.execute(text(DELETE_BY_ID), {"id": str(backdated.id)})

    [row] = _rows(migrated)
    assert row.timestamp == backdated.timestamp
    assert row.inserted_at > backdated.timestamp


@pytest.mark.parametrize(
    "timestamp", ["yesterday", "2026-09-23T08:15:30Z", "2026-09-23 08:15:30.123Z", ""]
)
def test_the_timestamp_shape_is_checked_by_the_database(migrated: Engine, timestamp: str) -> None:
    with pytest.raises(IntegrityError, match="CHECK"), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO audit_log (id, timestamp, component, level, event, actor, payload) "
                "VALUES ('x', :timestamp, 'store', 'info', 'a.b', 'system', '{}')"
            ),
            {"timestamp": timestamp},
        )

    assert _rows(migrated) == []


def test_recording_the_same_entry_twice_while_buffered_keeps_the_batch(
    migrated: Engine,
    store_sessions: StoreSessions,
    sink: StoreAuditSink,
    capsys: pytest.CaptureFixture[str],
) -> None:
    entry = _old_entry(days=0)
    other = _old_entry(days=0)

    with store_sessions.unit_of_work():
        sink.record(entry)
        with pytest.raises(StoreError, match="already waiting"):
            sink.record(entry)
        sink.record(other)

    assert sorted(row.id for row in _rows(migrated)) == sorted([str(entry.id), str(other.id)])
    assert capsys.readouterr().out == ""


def test_a_lost_deferred_entry_is_reported_and_the_rest_survive(
    migrated: Engine,
    store_sessions: StoreSessions,
    sink: StoreAuditSink,
    capsys: pytest.CaptureFixture[str],
) -> None:
    written = _old_entry(days=0)
    sink.record(written)
    before, after = _old_entry(days=0), _old_entry(days=0)

    lost = pytest.raises(StoreError, match="1 deferred audit row was lost")
    with lost, store_sessions.unit_of_work():
        sink.record(before)
        sink.record(written)  # already in the table: the replace trigger aborts it
        sink.record(after)

    ids = {row.id for row in _rows(migrated)}
    assert ids == {str(written.id), str(before.id), str(after.id)}
    [line] = [json.loads(raw) for raw in capsys.readouterr().out.splitlines()]
    assert line["event"] == AUDIT_WRITE_FAILED
    assert line["component"] == "store"
    assert line["payload"] == {"error_type": "AuditAppendOnlyViolation", "lost_count": 1}


def _triggers(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'audit_log'")
        )
        return set(rows.scalars())


def test_the_0002_downgrade_refuses_while_the_log_holds_a_row(migrated: Engine) -> None:
    kept = insert_aged(migrated, 1)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0001")

    with migrated.connect() as connection:
        ids = connection.execute(text("SELECT id FROM audit_log")).scalars().all()
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert ids == [kept]
    assert version == "0038"  # the whole downgrade rolled back


def test_0002_downgrades_to_0001_and_upgrades_again(migrated: Engine) -> None:
    Note.__table__.drop(migrated)  # type: ignore[attr-defined]
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0001")

    assert set(inspect(migrated).get_table_names()) == {"alembic_version"}
    assert _triggers(migrated) == set()

    assert run_migrations(migrated) == ("0001", "0038")
    assert set(inspect(migrated).get_table_names()) == {
        "alembic_version",
        "audit_log",
        "audit_archive",
        "input_versions",
        "claim_requirements",
        "cost_ledger",
        "offers",
        "criteria_versions",
        "offer_scores",
        "adaptations",
        "watcher_runs",
        "settings",
        "applications",
        "adaptation_rejections",
        "generation_jobs",
        "job_events",
        "answer_drafts",
        "answer_edits",
        "package_snapshots",
        "application_transitions",
        "resolution_attempts",
        "resolution_candidates",
        "posting_reads",
        "posting_match_decisions",
        "careers_health",
        "ensemble_runs",
        "ensemble_candidates",
        "ensemble_fallbacks",
        "ensemble_overrides",
        "employer_probes",
        "employer_declarations",
        "probe_host_backoffs",
        "probe_runs",
        "employer_entry_sitemaps",
        "hidden_offers",
        "observed_forms",
        "prefills",
    }
    assert _triggers(migrated) == ALL_TRIGGERS


def test_the_same_entry_cannot_be_recorded_twice(migrated: Engine, sink: StoreAuditSink) -> None:
    entry = _old_entry(days=0)
    sink.record(entry)
    before = [_row_dict(row) for row in _rows(migrated)]

    with pytest.raises(AuditAppendOnlyViolation) as raised:
        sink.record(entry)

    _assert_violation(raised)
    assert str(raised.value) == REPLACE_REJECTED
    assert [_row_dict(row) for row in _rows(migrated)] == before


def test_the_migration_creates_the_indexes_and_triggers(migrated: Engine) -> None:
    indexes = {index["name"] for index in inspect(migrated).get_indexes("audit_log")}
    triggers = _triggers(migrated)

    assert indexes == {
        "ix_audit_log_timestamp",
        "ix_audit_log_component",
        "ix_audit_log_offer_id",
        "ix_audit_log_inserted_at",  # from 0003, for retention
    }
    assert triggers == ALL_TRIGGERS
