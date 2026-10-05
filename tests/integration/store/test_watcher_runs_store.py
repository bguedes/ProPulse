"""``watcher_runs`` (migrations 0010 and 0011) and the ``BEGIN IMMEDIATE`` Offer add (story 2.3)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text

from propulse.adapters.store import (
    StoreOffers,
    StoreSessions,
    StoreWatcherRuns,
    WatcherRunRow,
    run_migrations,
)
from propulse.adapters.store.audit_log import AuditLogRow, to_row
from propulse.adapters.store.engine import BEGIN_MODE_OPTION, IMMEDIATE
from propulse.adapters.store.migrate import migration_config
from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer
from propulse.domain.watcher import DigestProblem, WatcherRun, WatcherStatus
from propulse.observability import AuditEntry
from propulse.ports.errors import StoreError, StoreUnavailable, WatcherRunsAppendOnlyViolation
from tests.integration.store.support import StatementSpy

START = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def runs(migrated: Engine) -> StoreWatcherRuns:
    return StoreWatcherRuns(StoreSessions(migrated))


def _run(status: WatcherStatus = "ok", *, hours: int = 0, **counts: int) -> WatcherRun:
    started = START + timedelta(hours=hours)
    return WatcherRun(
        id=uuid7(),
        started_at=started,
        finished_at=started + timedelta(seconds=2),
        trigger="schedule",
        status=status,
        error_kind=None if status == "ok" else "MailboxUnavailable",
        **counts,
    )


def test_the_table_has_the_run_columns(migrated: Engine) -> None:
    columns = {column["name"] for column in inspect(migrated).get_columns("watcher_runs")}

    assert columns == {
        "id",
        "started_at",
        "finished_at",
        "trigger",
        "status",
        "messages",
        "cards",
        "created",
        "duplicates",
        "unparsed",
        "ignored",
        "error_kind",
        "offending_digests",
    }


def test_an_empty_table_has_no_latest_run(runs: StoreWatcherRuns) -> None:
    assert runs.latest() is None
    assert runs.last_success() is None


def test_a_run_round_trips(runs: StoreWatcherRuns) -> None:
    run = _run(messages=2, cards=12, created=10, duplicates=2, unparsed=0)

    runs.record(run)

    assert runs.latest() == run
    assert runs.last_success() == run


def test_the_latest_and_the_last_success_are_read_by_start_time(runs: StoreWatcherRuns) -> None:
    success = _run("ok", hours=0)
    degraded = _run("degraded_auth", hours=12)
    older = _run("ok", hours=-12)
    for run in (success, degraded, older):
        runs.record(run)

    assert runs.latest() == degraded
    assert runs.last_success() == success
    assert runs.last_fetched() == success
    changed = _run("format_changed", hours=6)
    runs.record(changed)
    assert runs.last_fetched() == changed
    assert runs.last_success() == success


def test_insert_or_replace_cannot_rewrite_a_run(migrated: Engine, runs: StoreWatcherRuns) -> None:
    run = _run()
    runs.record(run)

    with pytest.raises(WatcherRunsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("INSERT OR REPLACE INTO watcher_runs SELECT * FROM watcher_runs"))
    assert runs.latest() == run


def test_rows_are_append_only(migrated: Engine, runs: StoreWatcherRuns) -> None:
    run = _run()
    runs.record(run)

    for statement in (
        "UPDATE watcher_runs SET status = 'format_changed'",
        "DELETE FROM watcher_runs",
    ):
        with pytest.raises(WatcherRunsAppendOnlyViolation), migrated.begin() as connection:
            connection.execute(text(statement))
    with pytest.raises(StoreError):
        runs.record(run)  # the same id, written once
    assert runs.latest() == run


def test_a_row_that_does_not_hold_a_run_is_a_store_error(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    with migrated.begin() as connection:
        connection.execute(
            WatcherRunRow.__table__.insert().values(
                id="not-a-uuid",
                started_at="2026-09-24T04:00:00.000Z",
                finished_at="2026-09-24T04:00:02.000Z",
                trigger="schedule",
                status="ok",
                messages=0,
                cards=0,
                created=0,
                duplicates=0,
                unparsed=0,
                ignored=0,
            )
        )

    with pytest.raises(StoreError, match="could not be read back"):
        runs.latest()


def test_the_checks_refuse_an_unknown_status_or_a_negative_count(migrated: Engine) -> None:
    base = {
        "id": str(uuid7()),
        "started_at": "2026-09-24T04:00:00.000Z",
        "finished_at": "2026-09-24T04:00:02.000Z",
        "trigger": "schedule",
        "status": "ok",
        "messages": 0,
        "cards": 0,
        "created": 0,
        "duplicates": 0,
        "unparsed": 0,
        "ignored": 0,
    }
    for change in ({"status": "lost"}, {"trigger": "cron"}, {"cards": -1}, {"ignored": -1}):
        with pytest.raises(Exception, match="CHECK constraint"), migrated.begin() as connection:
            connection.execute(WatcherRunRow.__table__.insert().values(**{**base, **change}))


def test_the_0010_downgrade_refuses_while_the_table_holds_a_row(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    runs.record(_run())

    with migrated.begin() as connection, pytest.raises(RuntimeError, match="holds rows"):
        command.downgrade(migration_config(connection), "0009")


def test_the_0010_downgrade_drops_an_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0009")
    assert "watcher_runs" not in inspect(migrated).get_table_names()

    assert run_migrations(migrated) == ("0009", "0035")


def test_an_offer_add_takes_the_write_lock_up_front(
    make_engine: Callable[..., Engine], spy: StatementSpy
) -> None:
    engine = make_engine()
    run_migrations(engine)
    offers = StoreOffers(StoreSessions(engine))
    raw = RawOffer(
        source=LINKEDIN_SOURCE,
        native_id="4000000101",
        title="Architecte",
        company="Nordlys Conseil",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4000000101/",
        snippet="Architecte · Nordlys Conseil · Paris",
    )
    before = len(_begins(spy))

    assert offers.add(raw, hydration="snippet_only", description=None).created

    assert _begins(spy)[before:][0] == "BEGIN IMMEDIATE"
    offers.list()  # a read keeps the plain, deferred transaction
    assert _begins(spy)[-1] == "BEGIN"


def _begins(spy: StatementSpy) -> list[str]:
    statements = [statement.strip().upper() for c in spy.connections for statement in c]
    return [statement for statement in statements if statement.startswith("BEGIN")]


def test_a_held_write_lock_makes_the_add_unavailable_and_closes_the_unit(
    make_engine: Callable[..., Engine],
) -> None:
    holder = make_engine()
    run_migrations(holder)
    waiter = make_engine(busy_timeout_ms=0)
    sessions = StoreSessions(waiter)
    raw = RawOffer(
        source=LINKEDIN_SOURCE,
        native_id="4000000102",
        title="Architecte",
        company="Atelier Quartz",
        listing_url="https://www.linkedin.com/jobs/view/4000000102/",
        snippet="Architecte · Atelier Quartz",
    )
    with holder.connect() as connection:
        connection.execution_options(**{BEGIN_MODE_OPTION: IMMEDIATE})
        with connection.begin():  # BEGIN IMMEDIATE: the write lock is held until the rollback
            with pytest.raises(StoreUnavailable):
                StoreOffers(sessions).add(raw, hydration="snippet_only", description=None)
            connection.rollback()

    sessions.audit().append(_audit_row())  # no unit is open: written at once, not buffered
    assert _audit_count(waiter) == 1
    assert StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).created
    with sessions.unit_of_work() as uow:  # the failed unit was closed: units open again
        assert uow.session is not None


def _audit_row() -> AuditLogRow:
    return to_row(
        AuditEntry(
            id=uuid7(),
            timestamp="2026-09-24T04:00:00.000Z",
            component=Component.WATCHER,
            level="info",
            event="watcher.run",
            actor="system",
        )
    )


def _audit_count(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM audit_log")).scalar_one())


# ------------------------------------------------ offending digests, migration 0011 (2.3a)

OFFENDING = (
    DigestProblem(sent_at=datetime(2026, 9, 24, 13, 38, 27, tzinfo=UTC), cards=4, unparsed=2),
    DigestProblem(sent_at=None, cards=0, unparsed=1),
)


def _offending_run() -> WatcherRun:
    return _run("format_changed", unparsed=3).model_copy(update={"offending_digests": OFFENDING})


def test_a_run_keeps_its_offending_digests(migrated: Engine, runs: StoreWatcherRuns) -> None:
    run = _offending_run()

    runs.record(run)

    assert runs.latest() == run
    with migrated.connect() as connection:
        stored = connection.execute(text("SELECT offending_digests FROM watcher_runs")).scalar()
    assert json.loads(stored) == [
        {"sent_at": "2026-09-24T13:38:27Z", "cards": 4, "unparsed": 2},
        {"sent_at": None, "cards": 0, "unparsed": 1},
    ]


def test_a_run_without_offending_digests_stores_null(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    runs.record(_run())

    with migrated.connect() as connection:
        stored = connection.execute(text("SELECT offending_digests FROM watcher_runs")).scalar()
    assert stored is None
    assert runs.latest().offending_digests == ()  # type: ignore[union-attr]


def test_the_offending_digests_stay_append_only(migrated: Engine, runs: StoreWatcherRuns) -> None:
    runs.record(_offending_run())

    with pytest.raises(WatcherRunsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("UPDATE watcher_runs SET offending_digests = NULL"))


def test_unreadable_offending_digests_are_a_store_error(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    run = _run()
    with migrated.begin() as connection:
        connection.execute(
            WatcherRunRow.__table__.insert().values(
                id=str(run.id),
                started_at="2026-09-24T04:00:00.000Z",
                finished_at="2026-09-24T04:00:02.000Z",
                trigger="schedule",
                status="format_changed",
                messages=0,
                cards=0,
                created=0,
                duplicates=0,
                unparsed=0,
                ignored=0,
                offending_digests='[{"sent_at": "2026-09-24T13:38:27", "cards": 0}]',
            )
        )

    with pytest.raises(StoreError, match="could not be read back"):
        runs.latest()


def test_the_0011_downgrade_refuses_while_a_run_names_digests(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    runs.record(_offending_run())

    with migrated.begin() as connection, pytest.raises(RuntimeError, match="offending digests"):
        command.downgrade(migration_config(connection), "0010")


def test_the_0011_downgrade_drops_the_column_when_every_value_is_null(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    runs.record(_run())

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0010")
    columns = {column["name"] for column in inspect(migrated).get_columns("watcher_runs")}
    assert "offending_digests" not in columns
    with pytest.raises(WatcherRunsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM watcher_runs"))  # the triggers survived

    assert run_migrations(migrated) == ("0010", "0035")


# ------------------------------------------------------------ interrupted runs (0014, review H6)


def test_an_interrupted_run_round_trips(runs: StoreWatcherRuns) -> None:
    run = _run("interrupted")

    runs.record(run)

    assert runs.latest() == run


def test_the_snapshot_reads_the_last_settled_run_past_an_interrupted_one(
    runs: StoreWatcherRuns,
) -> None:
    assert runs.snapshot() == (None, None, None)
    degraded = _run("degraded_auth")
    interrupted = _run("interrupted", hours=1)
    runs.record(degraded)
    runs.record(interrupted)

    snapshot = runs.snapshot()

    assert (snapshot.latest, snapshot.last_success, snapshot.last_settled) == (
        interrupted,
        None,
        degraded,
    )


def test_the_0014_rebuild_keeps_the_rows_the_index_and_the_triggers(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    run = _offending_run()
    runs.record(run)

    indexes = {index["name"] for index in inspect(migrated).get_indexes("watcher_runs")}
    assert "ix_watcher_runs_started_at" in indexes
    assert runs.latest() == run
    with pytest.raises(WatcherRunsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM watcher_runs"))
    with pytest.raises(StoreError):
        runs.record(run)  # the same id again: the insert trigger survived


def test_the_0014_downgrade_refuses_while_a_run_is_interrupted(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    runs.record(_run("interrupted"))

    with migrated.begin() as connection, pytest.raises(RuntimeError, match="interrupted"):
        command.downgrade(migration_config(connection), "0013")


def test_the_0014_downgrade_restores_the_previous_statuses(
    migrated: Engine, runs: StoreWatcherRuns
) -> None:
    run = _run("failed")
    runs.record(run)

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0013")
    assert runs.latest() == run
    with pytest.raises(StoreError) as refused:
        runs.record(_run("interrupted", hours=1))
    assert "CHECK constraint" in str(refused.value.__cause__)
    with pytest.raises(WatcherRunsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM watcher_runs"))

    assert run_migrations(migrated) == ("0013", "0035")
