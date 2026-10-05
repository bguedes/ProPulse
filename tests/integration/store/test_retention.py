"""Retention: rows older than 90 days move, atomically, into one append-only archive row."""

import re
import zlib
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.orm import Session

from propulse.adapters.store import (
    AuditArchiveRow,
    AuditLogRow,
    StoreAuditSink,
    StoreSessions,
    compact_audit_log,
    retention,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    ARCHIVE_DELETE_REJECTED,
    ARCHIVE_REPLACE_REJECTED,
    ARCHIVE_UPDATE_REJECTED,
    RETENTION_CUTOFF_SQL,
)
from propulse.adapters.store.migrate import migration_config
from propulse.adapters.store.retention import CODEC, NOTHING_ARCHIVED, Compaction, decode_blob
from propulse.domain.components import Component
from propulse.observability import format_timestamp
from propulse.ports.errors import AuditAppendOnlyViolation, StoreError
from tests.integration.store.support import aged_entry, insert_aged

TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z")
ARCHIVE_TRIGGERS = {
    "audit_archive_no_update",
    "audit_archive_no_delete",
    "audit_archive_no_replace",
}


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def store_sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


def _live(engine: Engine) -> list[dict[str, Any]]:
    """Every live row, every column, in ``timestamp, id`` order."""
    with Session(engine) as session:
        rows = session.scalars(select(AuditLogRow).order_by(AuditLogRow.timestamp, AuditLogRow.id))
        return [{column: getattr(row, column) for column in _columns()} for row in rows]


def _columns() -> list[str]:
    return [column.key for column in AuditLogRow.__table__.columns]


def _archives(engine: Engine) -> list[AuditArchiveRow]:
    with Session(engine) as session:
        return list(session.scalars(select(AuditArchiveRow)))


def test_only_rows_older_than_90_days_are_archived_and_deleted(
    migrated: Engine, store_sessions: StoreSessions
) -> None:
    old = insert_aged(migrated, days=91)
    young = insert_aged(migrated, days=89)
    fresh = aged_entry(0)
    StoreAuditSink(store_sessions).record(fresh)

    result = compact_audit_log(store_sessions)

    [archive] = _archives(migrated)
    assert result == Compaction(1, archive.id)
    assert {row["id"] for row in _live(migrated)} == {young, str(fresh.id)}
    assert old not in {row["id"] for row in _live(migrated)}


def test_the_archive_holds_exactly_the_removed_rows(
    migrated: Engine, store_sessions: StoreSessions
) -> None:
    offer = aged_entry(0).id  # any UUID
    for days, component in ((120, Component.SCORER), (95, Component.JUDGE), (91, Component.API)):
        entry = aged_entry(
            days,
            component=component,
            offer_id=offer,
            payload={"n": days},
            detail={"why": "über"},
        )
        insert_aged(migrated, days, entry)
    insert_aged(migrated, days=10)
    before = _live(migrated)
    removed = before[:3]
    started = format_timestamp(datetime.now(UTC))

    result = compact_audit_log(store_sessions)

    [archive] = _archives(migrated)
    assert result.row_count == 3 == archive.row_count
    assert result.archive_id == archive.id
    assert archive.codec == CODEC == "zlib+jsonl"
    assert archive.first_timestamp == removed[0]["timestamp"]
    assert archive.last_timestamp == removed[-1]["timestamp"]
    assert TIMESTAMP.fullmatch(archive.archived_at)
    assert archive.archived_at >= started
    assert archive.first_inserted_at == min(row["inserted_at"] for row in removed)
    assert archive.last_inserted_at == max(row["inserted_at"] for row in removed)
    assert TIMESTAMP.fullmatch(archive.cutoff)
    assert archive.last_inserted_at < archive.cutoff <= before[3]["inserted_at"]
    assert decode_blob(archive.blob, archive.codec) == removed
    lines = zlib.decompress(archive.blob).decode("ascii").splitlines()
    assert len(lines) == 3
    assert _live(migrated) == before[3:]


def test_a_second_pass_with_nothing_old_writes_nothing(
    migrated: Engine, store_sessions: StoreSessions
) -> None:
    insert_aged(migrated, days=91)
    assert compact_audit_log(store_sessions).row_count == 1

    assert compact_audit_log(store_sessions) == NOTHING_ARCHIVED

    assert len(_archives(migrated)) == 1


def test_an_empty_log_writes_nothing(migrated: Engine, store_sessions: StoreSessions) -> None:
    assert compact_audit_log(store_sessions) == NOTHING_ARCHIVED
    assert _archives(migrated) == []


def test_many_old_rows_are_deleted_in_batches(
    migrated: Engine, store_sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "DELETE_BATCH", 2)
    ids = [insert_aged(migrated, days=100) for _ in range(5)]

    assert compact_audit_log(store_sessions).row_count == 5

    assert _live(migrated) == []
    [archive] = _archives(migrated)
    assert sorted(row["id"] for row in decode_blob(archive.blob, archive.codec)) == sorted(ids)


def test_a_failed_archive_insert_changes_nothing(
    migrated: Engine, store_sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    insert_aged(migrated, days=91)
    before = _live(migrated)
    monkeypatch.setattr(retention, "encode_rows", lambda rows: None)  # blob is NOT NULL

    with pytest.raises(StoreError) as raised:
        compact_audit_log(store_sessions)

    assert "INSERT" not in str(raised.value)
    assert _live(migrated) == before
    assert _archives(migrated) == []


def test_a_failed_delete_changes_nothing(
    migrated: Engine, store_sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    insert_aged(migrated, days=91)
    monkeypatch.setattr(retention, "RETENTION_CUTOFF_SQL", "'9999-12-31T00:00:00.000Z'")
    StoreAuditSink(store_sessions).record(aged_entry(0))  # selected, but the trigger refuses it
    before = _live(migrated)

    with pytest.raises(AuditAppendOnlyViolation):
        compact_audit_log(store_sessions)

    assert _live(migrated) == before
    assert _archives(migrated) == []


def test_retention_and_the_delete_trigger_share_the_cutoff(migrated: Engine) -> None:
    with migrated.connect() as connection:
        trigger_sql = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE name = 'audit_log_no_recent_delete'")
        ).scalar_one()

    assert f"OLD.inserted_at >= {RETENTION_CUTOFF_SQL}" in trigger_sql
    assert retention.RETENTION_CUTOFF_SQL == RETENTION_CUTOFF_SQL


# --------------------------------------------------------------------------- append-only archive


@pytest.fixture
def archived(migrated: Engine, store_sessions: StoreSessions) -> str:
    insert_aged(migrated, days=91)
    archive_id = compact_audit_log(store_sessions).archive_id
    assert archive_id is not None
    return archive_id


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE audit_archive SET row_count = 99 WHERE id = :id", ARCHIVE_UPDATE_REJECTED),
        ("DELETE FROM audit_archive WHERE id = :id", ARCHIVE_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO audit_archive "
            "(id, archived_at, first_timestamp, last_timestamp, first_inserted_at, "
            "last_inserted_at, cutoff, row_count, codec, blob) "
            "VALUES (:id, 'a', 'b', 'c', 'e', 'f', 'g', 1, 'd', x'00')",
            ARCHIVE_REPLACE_REJECTED,
        ),
    ],
    ids=["update", "delete", "replace"],
)
def test_the_archive_is_append_only(
    migrated: Engine, store_sessions: StoreSessions, archived: str, statement: str, message: str
) -> None:
    [before] = _archives(migrated)

    with pytest.raises(AuditAppendOnlyViolation) as raised, store_sessions.unit_of_work() as uow:
        uow.session.execute(text(statement), {"id": archived})
        uow.commit()

    assert isinstance(raised.value, StoreError)
    assert str(raised.value) == message
    [after] = _archives(migrated)
    assert (after.id, after.row_count, after.blob) == (before.id, before.row_count, before.blob)


def test_the_migration_creates_the_archive_table_and_triggers(migrated: Engine) -> None:
    columns = {column["name"] for column in inspect(migrated).get_columns("audit_archive")}
    with migrated.connect() as connection:
        triggers = set(
            connection.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'trigger' AND tbl_name = 'audit_archive'"
                )
            ).scalars()
        )

    assert columns == {
        "id",
        "archived_at",
        "first_timestamp",
        "last_timestamp",
        "first_inserted_at",
        "last_inserted_at",
        "cutoff",
        "row_count",
        "codec",
        "blob",
    }
    assert triggers == ARCHIVE_TRIGGERS


def test_an_unknown_codec_is_refused(migrated: Engine, archived: str) -> None:
    [archive] = _archives(migrated)

    with pytest.raises(StoreError, match="unsupported codec"):
        decode_blob(archive.blob, "gzip+jsonl")

    assert len(decode_blob(archive.blob, archive.codec)) == 1


def test_retention_filters_on_an_inserted_at_index(migrated: Engine) -> None:
    indexes = {index["name"]: index for index in inspect(migrated).get_indexes("audit_log")}

    assert indexes["ix_audit_log_inserted_at"]["column_names"] == ["inserted_at"]


def test_a_downgrade_refuses_while_archives_exist(migrated: Engine, archived: str) -> None:
    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0002")

    assert [archive.id for archive in _archives(migrated)] == [archived]
    assert _version(migrated) == "0032"  # the whole downgrade rolled back, head included


def test_a_downgrade_without_archives_drops_the_table_and_index(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0002")

    assert "audit_archive" not in inspect(migrated).get_table_names()
    names = {index["name"] for index in inspect(migrated).get_indexes("audit_log")}
    assert "ix_audit_log_inserted_at" not in names
    assert _version(migrated) == "0002"


def _version(engine: Engine) -> str:
    with engine.connect() as connection:
        return str(connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one())
