"""StoreAuditQuery: filters in SQL, chronological order, full entries; the read-only engine."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
import sqlcipher3.dbapi2
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from propulse.adapters.store import (
    AuditLogRow,
    StoreAuditQuery,
    StoreAuditSink,
    StoreSessions,
    build_engine,
    compact_audit_log,
    run_migrations,
)
from propulse.adapters.store.audit_log import to_entry, to_row
from propulse.adapters.store.engine import BUSY_TIMEOUT_MS, key_statement
from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.observability import AuditCriteria, AuditEntry, format_timestamp
from propulse.ports.errors import StoreError, StoreKeyRejected, StoreUnavailable
from tests.integration.store.support import StatementSpy, aged_entry, insert_aged

O1 = UUID("0192f0c4-8a1e-7cc0-9d2a-3f4b5c6d7e81")
O2 = UUID("0192f0c4-8a1e-7cc0-9d2a-3f4b5c6d7e82")
D1 = datetime(2026, 9, 1, tzinfo=UTC)
D2 = datetime(2026, 9, 2, tzinfo=UTC)
D3 = datetime(2026, 9, 3, tzinfo=UTC)
COMPONENTS = (Component.SCORER, Component.WATCHER, Component.JUDGE)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sink(migrated: Engine) -> StoreAuditSink:
    return StoreAuditSink(StoreSessions(migrated))


@pytest.fixture
def query(migrated: Engine) -> StoreAuditQuery:
    return StoreAuditQuery(StoreSessions(migrated))


def _entry(
    moment: datetime, component: Component, offer: UUID | None, **fields: object
) -> AuditEntry:
    return AuditEntry.model_validate(
        {
            "id": uuid7(),
            "timestamp": format_timestamp(moment),
            "component": component,
            "level": "info",
            "event": "stage.completed",
            "actor": "system",
            "offer_id": offer,
            **fields,
        }
    )


@pytest.fixture
def seeded(sink: StoreAuditSink) -> list[AuditEntry]:
    """3 components x 2 offers (and none) x 3 days, recorded newest first; oldest first here."""
    entries = [
        _entry(day + timedelta(hours=hour), component, offer, detail={"n": hour})
        for day in (D1, D2, D3)
        for hour, (component, offer) in enumerate(
            (component, offer) for component in COMPONENTS for offer in (O1, O2, None)
        )
    ]
    for entry in reversed(entries):
        sink.record(entry)
    return sorted(entries, key=lambda entry: (entry.timestamp, str(entry.id)))


def _matching(
    entries: list[AuditEntry],
    *,
    component: Component | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    offer: UUID | None = None,
) -> list[AuditEntry]:
    return [
        entry
        for entry in entries
        if (component is None or entry.component == component)
        and (since is None or entry.timestamp >= format_timestamp(since))
        and (until is None or entry.timestamp < format_timestamp(until))
        and (offer is None or entry.offer_id == offer)
    ]


def test_the_filter_combination_returns_only_matching_rows_in_order(
    query: StoreAuditQuery, seeded: list[AuditEntry]
) -> None:
    criteria = AuditCriteria(component=Component.SCORER, since=D1, until=D3, offer_id=O1)

    found = query.find(criteria)

    expected = _matching(seeded, component=Component.SCORER, since=D1, until=D3, offer=O1)
    assert found == expected
    assert len(found) == 2
    assert [entry.timestamp for entry in found] == sorted(entry.timestamp for entry in found)


@pytest.mark.parametrize(
    "filters",
    [
        {"component": Component.WATCHER},
        {"since": D2},
        {"until": D2},
        {"offer": O2},
        {},
    ],
    ids=["component", "since", "until", "offer", "none"],
)
def test_each_filter_alone_returns_its_subset(
    query: StoreAuditQuery, seeded: list[AuditEntry], filters: dict[str, object]
) -> None:
    criteria = AuditCriteria.model_validate(
        {("offer_id" if name == "offer" else name): value for name, value in filters.items()}
    )

    found = query.find(criteria)

    assert found == _matching(seeded, **filters)  # type: ignore[arg-type]
    assert 0 < len(found) <= len(seeded)


def test_filters_that_match_nothing_return_an_empty_list(
    query: StoreAuditQuery, seeded: list[AuditEntry]
) -> None:
    assert query.find(AuditCriteria(component=Component.GATEWAY)) == []
    assert query.find(AuditCriteria(since=D3 + timedelta(days=1))) == []


def test_entries_come_back_whole_with_detail(query: StoreAuditQuery, sink: StoreAuditSink) -> None:
    entry = _entry(
        D1,
        Component.CV_ADAPTER,
        O1,
        run_key="0123456789abcdef",
        input_hash="fedcba9876543210",
        status="ok",
        duration_ms=12,
        cost_micro_eur=3400,
        provider="ollama",
        model="qwen",
        payload={"tags": ["a", "b"], "score": 0.5, "flag": True, "none": None},
        detail={"rationale": "Senior Data Architect", "nested": {"list": [1, 2]}},
    )
    sink.record(entry)

    assert query.find(AuditCriteria()) == [entry]


def test_equal_timestamps_are_ordered_by_id(query: StoreAuditQuery, sink: StoreAuditSink) -> None:
    first, second = (_entry(D1, Component.SCORER, None) for _ in range(2))
    sink.record(second)
    sink.record(first)

    assert [entry.id for entry in query.find(AuditCriteria())] == [first.id, second.id]


def test_sub_millisecond_bounds_keep_since_inclusive_and_until_exclusive(
    query: StoreAuditQuery, sink: StoreAuditSink
) -> None:
    at = _entry(D1, Component.SCORER, None)  # stored as ...00:00:00.000Z
    sink.record(at)
    half_ms = timedelta(microseconds=500)

    assert query.find(AuditCriteria(since=D1)) == [at]
    assert query.find(AuditCriteria(since=D1 + half_ms)) == []
    assert query.find(AuditCriteria(until=D1 + half_ms)) == [at]
    assert query.find(AuditCriteria(until=D1)) == []


def test_archived_rows_are_never_returned(
    migrated: Engine, query: StoreAuditQuery, sink: StoreAuditSink
) -> None:
    old = insert_aged(migrated, days=91)
    fresh = aged_entry(0)
    sink.record(fresh)
    assert compact_audit_log(StoreSessions(migrated)).row_count == 1

    returned = [str(entry.id) for entry in query.find(AuditCriteria())]
    assert returned == [str(fresh.id)]
    assert old not in returned


def test_a_row_that_is_not_a_valid_entry_is_a_store_error(
    migrated: Engine, query: StoreAuditQuery
) -> None:
    row = to_row(aged_entry(0))
    columns = {column.key: getattr(row, column.key) for column in AuditLogRow.__table__.columns}
    columns.pop("inserted_at")
    columns["payload"] = "not json"
    names = ", ".join(columns)
    values = ", ".join(f":{name}" for name in columns)
    with migrated.begin() as connection:
        connection.execute(text(f"INSERT INTO audit_log ({names}) VALUES ({values})"), columns)

    with pytest.raises(StoreError) as raised:
        query.find(AuditCriteria())

    assert "not json" not in str(raised.value)


def test_to_entry_is_the_reverse_of_to_row() -> None:
    entry = _entry(D2, Component.JUDGE, O2, payload={"k": "v"}, detail={"d": [1]})

    assert to_entry(to_row(entry)) == entry


def test_an_unmigrated_database_is_unavailable(make_engine: Callable[..., Engine]) -> None:
    with pytest.raises(StoreUnavailable):
        StoreAuditQuery(StoreSessions(make_engine())).find(AuditCriteria())


def test_a_wrong_key_is_rejected(
    migrated: Engine, make_engine: Callable[..., Engine], seeded: list[AuditEntry]
) -> None:
    migrated.dispose()

    with pytest.raises(StoreKeyRejected):
        StoreAuditQuery(StoreSessions(make_engine(engine_key="ab" * 32))).find(AuditCriteria())


# --------------------------------------------------------------------------- read-only engine


@pytest.fixture
def reader(migrated: Engine, db_path: Path, key: str, seeded: list[AuditEntry]) -> Iterator[Engine]:
    engine = build_engine(db_path, key, read_only=True)
    yield engine
    engine.dispose()


def _count(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(AuditLogRow)) or 0


def test_the_read_only_engine_reads(reader: Engine, seeded: list[AuditEntry]) -> None:
    assert StoreAuditQuery(StoreSessions(reader)).find(AuditCriteria()) == seeded


def test_the_read_only_engine_refuses_an_audit_append(
    reader: Engine, migrated: Engine, seeded: list[AuditEntry]
) -> None:
    with pytest.raises(StoreError):
        StoreAuditSink(StoreSessions(reader)).record(aged_entry(0))

    assert _count(migrated) == len(seeded)


def test_the_read_only_engine_refuses_a_unit_of_work_write(
    reader: Engine, migrated: Engine, seeded: list[AuditEntry]
) -> None:
    with pytest.raises(StoreError), StoreSessions(reader).unit_of_work() as uow:
        uow.session.add(to_row(aged_entry(0)))
        uow.commit()

    assert _count(migrated) == len(seeded)


def test_query_only_follows_the_unchanged_setup_statements(
    spy: StatementSpy, db_path: Path, key: str, migrated: Engine
) -> None:
    migrated.dispose()
    engine = build_engine(db_path, key, read_only=True)
    try:
        with engine.connect():
            pass
    finally:
        engine.dispose()

    statements = spy.connections[-1]
    setup = [statement.strip() for statement in statements[:8]]
    assert setup == [
        f"PRAGMA key = \"x'{key}'\"",
        "PRAGMA cipher_compatibility = 4",
        "PRAGMA cipher_log_level = NONE",
        f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}",
        "SELECT count(*) FROM sqlite_master",
        "PRAGMA journal_mode",  # read, never set: a reader leaves the file as it found it
        "PRAGMA foreign_keys=ON",
        "PRAGMA query_only = 1",
    ]


@pytest.mark.parametrize("make_file", ["empty", "rollback-journal"])
def test_the_read_only_engine_refuses_a_file_not_in_wal_and_leaves_it_untouched(
    db_path: Path, key: str, make_file: str
) -> None:
    if make_file == "empty":
        db_path.write_bytes(b"")
    else:  # a keyed store never switched to WAL
        writer = sqlcipher3.dbapi2.connect(str(db_path))
        writer.execute(key_statement(key))
        writer.execute("CREATE TABLE t (x)")
        writer.commit()
        writer.close()
    before = db_path.read_bytes()
    engine = build_engine(db_path, key, read_only=True)
    try:
        with pytest.raises(StoreUnavailable), engine.connect():
            pass
    finally:
        engine.dispose()

    assert db_path.read_bytes() == before
    assert sorted(path.name for path in db_path.parent.iterdir()) == [db_path.name]


def test_the_default_engine_is_not_query_only(spy: StatementSpy, migrated: Engine) -> None:
    migrated.dispose()
    with migrated.connect():
        pass

    assert not any("query_only" in statement for statement in spy.connections[-1])
