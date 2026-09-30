"""The two session paths: an explicit-commit unit of work and a deferred, append-only audit."""

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlcipher3.dbapi2
from sqlalchemy import Engine, delete, event, select, text, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Executable

from propulse.adapters.store import StoreSessions
from propulse.adapters.store.engine import key_statement
from propulse.ports.errors import StoreError, StoreUnavailable
from tests.integration.store.support import (
    Base,
    Note,
    Trail,
    note_bodies,
    note_count,
    trail_events,
)

LOCK_FREE_SECONDS = 1.0
THREAD_WAIT_SECONDS = 5.0
SLOW_FLUSH_SECONDS = 0.2
SHORT_BUSY_TIMEOUT_MS = 50


class _DomainFailureError(Exception):
    """Raised inside a unit of work to force its rollback."""


class _UnexpectedError(Exception):
    """Neither a SQLAlchemy nor a store error: something the adapter did not foresee."""


def _raise_unexpected(*args: object, **kwargs: object) -> None:
    raise _UnexpectedError


def test_unit_of_work_commits_only_when_asked(engine: Engine, sessions: StoreSessions) -> None:
    with sessions.unit_of_work() as uow:
        uow.session.add(Note(body="kept"))
        uow.commit()
    with sessions.unit_of_work() as uow:
        uow.session.add(Note(body="dropped"))

    assert note_bodies(engine) == ["kept"]


def test_unit_of_work_rolls_back_on_explicit_rollback(
    engine: Engine, sessions: StoreSessions
) -> None:
    with sessions.unit_of_work() as uow:
        uow.session.add(Note(body="discarded"))
        uow.session.flush()
        uow.rollback()
        uow.session.add(Note(body="committed"))
        uow.commit()

    assert note_bodies(engine) == ["committed"]


def test_unit_of_work_session_requires_an_open_unit(sessions: StoreSessions) -> None:
    uow = sessions.unit_of_work()

    with pytest.raises(StoreError, match="not open"):
        _ = uow.session


def test_unit_of_work_cannot_be_entered_twice(sessions: StoreSessions) -> None:
    uow = sessions.unit_of_work()

    with uow, pytest.raises(StoreError, match="already open"):
        uow.__enter__()


def test_unit_of_work_continues_after_a_failed_commit(
    engine: Engine, sessions: StoreSessions
) -> None:
    with sessions.unit_of_work() as uow:
        uow.session.add(Note(id=1, body="first"))
        uow.commit()

    with sessions.unit_of_work() as uow:
        uow.session.add(Note(id=1, body="duplicate"))
        with pytest.raises(StoreError) as caught:
            uow.commit()
        uow.session.add(Note(id=2, body="second"))
        uow.commit()

    assert "duplicate" not in str(caught.value)
    assert note_bodies(engine) == ["first", "second"]


def test_audit_row_survives_a_failed_unit_of_work_without_a_lock_wait(
    engine: Engine, sessions: StoreSessions
) -> None:
    audit = sessions.audit()
    started = time.monotonic()

    with pytest.raises(_DomainFailureError), sessions.unit_of_work() as uow:
        uow.session.add(Note(body="domain row"))
        uow.session.flush()  # the unit of work now holds the write lock
        audit.append(Trail(event="failed"))
        assert trail_events(engine) == []
        raise _DomainFailureError

    assert time.monotonic() - started < LOCK_FREE_SECONDS
    assert note_count(engine) == 0
    assert trail_events(engine) == ["failed"]


def test_audit_row_is_written_after_the_domain_commit(
    engine: Engine, sessions: StoreSessions
) -> None:
    audit = sessions.audit()
    started = time.monotonic()

    with sessions.unit_of_work() as uow:
        uow.session.add(Note(body="domain row"))
        uow.session.flush()
        audit.append(Trail(event="completed"))
        uow.commit()
        assert note_bodies(engine) == ["domain row"]
        assert trail_events(engine) == []

    assert time.monotonic() - started < LOCK_FREE_SECONDS
    assert trail_events(engine) == ["completed"]


def test_deferred_rows_are_written_in_append_order(engine: Engine, sessions: StoreSessions) -> None:
    audit = sessions.audit()

    with sessions.unit_of_work():
        for event in ("started", "scored", "completed"):
            audit.append(Trail(event=event))

    assert trail_events(engine) == ["started", "scored", "completed"]


def test_deferred_rows_wait_for_the_last_open_unit(engine: Engine, sessions: StoreSessions) -> None:
    audit = sessions.audit()

    with sessions.unit_of_work():
        with sessions.unit_of_work():
            audit.append(Trail(event="inner"))
        assert trail_events(engine) == []

    assert trail_events(engine) == ["inner"]


def test_audit_append_commits_without_a_unit_of_work(
    engine: Engine, sessions: StoreSessions
) -> None:
    audit = sessions.audit()

    audit.append(Trail(event="started"))
    assert trail_events(engine) == ["started"]
    audit.append(Trail(event="completed"))

    assert trail_events(engine) == ["started", "completed"]


def test_lost_deferred_rows_raise_a_store_error_naming_the_count(
    engine: Engine, sessions: StoreSessions, capsys: pytest.CaptureFixture[str]
) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))
    uow = sessions.unit_of_work()

    with pytest.raises(StoreError, match="1 deferred audit row was lost"), uow:
        uow.session.add(Note(body="committed"))
        uow.commit()
        audit.append(Trail(id=7, event="clash"))
        audit.append(Trail(event="innocent"))

    assert note_bodies(engine) == ["committed"]
    assert trail_events(engine) == ["first", "innocent"]
    [line] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert line["event"] == "observability.audit_write_failed"
    assert line["payload"] == {"error_type": "StoreError", "lost_count": 1}


def test_one_bad_buffered_row_loses_only_itself(
    engine: Engine, sessions: StoreSessions, capsys: pytest.CaptureFixture[str]
) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))

    with pytest.raises(StoreError, match="1 deferred audit row was lost"), sessions.unit_of_work():
        audit.append(Trail(event="before"))
        audit.append(Trail(id=7, event="duplicate id"))
        audit.append(Trail(event="after"))

    assert trail_events(engine) == ["first", "before", "after"]
    out = capsys.readouterr().out
    assert "duplicate id" not in out
    assert "INSERT" not in out


def test_lost_deferred_rows_are_noted_on_the_exception_in_flight(
    engine: Engine, sessions: StoreSessions
) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))

    with pytest.raises(_DomainFailureError) as caught, sessions.unit_of_work():
        audit.append(Trail(id=7, event="clash"))
        raise _DomainFailureError

    assert any("1 deferred audit row was lost" in note for note in caught.value.__notes__)
    assert trail_events(engine) == ["first"]


def test_audit_session_rejects_an_orm_update(engine: Engine, sessions: StoreSessions) -> None:
    sessions.audit().append(Trail(event="original"))

    with sessions._audit() as session:
        row = session.scalars(select(Trail)).one()
        row.event = "rewritten"
        with pytest.raises(StoreError, match="append-only"):
            session.commit()

    assert trail_events(engine) == ["original"]


def test_audit_session_rejects_an_orm_delete(engine: Engine, sessions: StoreSessions) -> None:
    sessions.audit().append(Trail(event="kept"))

    with sessions._audit() as session:
        row = session.scalars(select(Trail)).one()
        session.delete(row)
        with pytest.raises(StoreError, match="append-only"):
            session.commit()

    assert trail_events(engine) == ["kept"]


@pytest.mark.parametrize(
    "statement",
    [
        update(Trail).values(event="rewritten"),
        delete(Trail),
        text("DELETE FROM trail"),
    ],
    ids=["update", "delete", "raw-sql"],
)
def test_audit_session_rejects_bulk_statements(
    engine: Engine, sessions: StoreSessions, statement: Executable
) -> None:
    sessions.audit().append(Trail(event="kept"))

    with sessions._audit() as session, pytest.raises(StoreError, match="append-only"):
        session.execute(statement)

    assert trail_events(engine) == ["kept"]


def test_append_rejects_a_persistent_row(engine: Engine, sessions: StoreSessions) -> None:
    sessions.audit().append(Trail(event="original"))

    with Session(engine) as session:
        row = session.scalars(select(Trail)).one()
        row.event = "rewritten"
        with pytest.raises(StoreError, match="new, never-persisted"):
            sessions.audit().append(row)
        session.rollback()

    assert trail_events(engine) == ["original"]


def test_append_rejects_a_detached_row(engine: Engine, sessions: StoreSessions) -> None:
    row = Trail(event="original")
    sessions.audit().append(row)

    row.event = "rewritten"
    with pytest.raises(StoreError, match="new, never-persisted"):
        sessions.audit().append(row)

    assert trail_events(engine) == ["original"]


@pytest.mark.parametrize("value", [object(), "a string", {"event": "dict"}])
def test_append_rejects_a_non_mapped_value(
    engine: Engine, sessions: StoreSessions, value: object
) -> None:
    with pytest.raises(StoreError, match="new, never-persisted"):
        sessions.audit().append(value)

    assert trail_events(engine) == []


def test_immediate_append_failure_is_a_store_error(engine: Engine, sessions: StoreSessions) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))

    with pytest.raises(StoreError):
        audit.append(Trail(id=7, event="clash"))

    assert trail_events(engine) == ["first"]


def test_concurrent_append_is_buffered_without_a_lock_wait(
    engine: Engine, sessions: StoreSessions
) -> None:
    audit = sessions.audit()
    flushed = threading.Event()
    appended = threading.Event()
    errors: list[BaseException] = []

    def unit() -> None:
        try:
            with sessions.unit_of_work() as uow:
                uow.session.add(Note(body="domain row"))
                uow.session.flush()  # this thread's unit of work holds the write lock
                audit.append(Trail(event="a1"))
                flushed.set()
                appended.wait(THREAD_WAIT_SECONDS)
                audit.append(Trail(event="a2"))
                uow.commit()
        except BaseException as err:  # surfaced to the main thread below
            errors.append(err)

    worker = threading.Thread(target=unit)
    worker.start()
    assert flushed.wait(THREAD_WAIT_SECONDS)
    started = time.monotonic()
    audit.append(Trail(event="b1"))
    elapsed = time.monotonic() - started
    appended.set()
    worker.join(THREAD_WAIT_SECONDS)

    assert errors == []
    assert elapsed < LOCK_FREE_SECONDS
    assert note_bodies(engine) == ["domain row"]
    assert trail_events(engine) == ["a1", "b1", "a2"]


def test_append_during_a_buffer_flush_waits_its_turn(
    engine: Engine, sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = sessions._writer
    real_write = writer._write
    flushing = threading.Event()

    def slow_write(rows: list[object]) -> tuple[int, StoreError | None]:
        if len(rows) > 1:  # the buffer flush, not the late immediate append
            flushing.set()
            time.sleep(SLOW_FLUSH_SECONDS)
        return real_write(rows)

    monkeypatch.setattr(writer, "_write", slow_write)
    audit = sessions.audit()
    late = threading.Thread(
        target=lambda: flushing.wait(THREAD_WAIT_SECONDS) and audit.append(Trail(event="late"))
    )
    late.start()

    with sessions.unit_of_work():
        audit.append(Trail(event="first"))
        audit.append(Trail(event="second"))
    late.join(THREAD_WAIT_SECONDS)

    assert trail_events(engine) == ["first", "second", "late"]


def test_unit_of_work_cannot_open_during_an_audit_write(
    make_engine: Callable[..., Engine],
) -> None:
    engine = make_engine(busy_timeout_ms=SHORT_BUSY_TIMEOUT_MS)
    Base.metadata.create_all(engine)
    sessions = StoreSessions(engine)
    writing = threading.Event()
    errors: list[BaseException] = []

    def hold_the_write_lock(session: Session) -> None:
        writing.set()  # the audit row is flushed: its session holds SQLite's write lock
        time.sleep(SLOW_FLUSH_SECONDS)

    event.listen(sessions._audit, "before_commit", hold_the_write_lock)

    def unit() -> None:
        writing.wait(THREAD_WAIT_SECONDS)
        try:
            with sessions.unit_of_work() as uow:
                uow.session.add(Note(body="after the audit write"))
                uow.commit()
        except BaseException as err:  # surfaced to the main thread below
            errors.append(err)

    worker = threading.Thread(target=unit)
    worker.start()
    sessions.audit().append(Trail(event="first"))
    worker.join(THREAD_WAIT_SECONDS)

    assert errors == []
    assert note_bodies(engine) == ["after the audit write"]
    assert trail_events(engine) == ["first"]


def test_unexpected_rollback_failure_still_releases_the_unit(
    engine: Engine, sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    uow = sessions.unit_of_work()

    with pytest.raises(_UnexpectedError), uow:
        monkeypatch.setattr(uow.session, "rollback", _raise_unexpected)

    sessions.audit().append(Trail(event="after"))
    assert trail_events(engine) == ["after"]


def test_unexpected_buffer_write_failure_counts_the_lost_rows(
    engine: Engine,
    sessions: StoreSessions,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit = sessions.audit()

    uow = sessions.unit_of_work()

    with pytest.raises(StoreError, match="2 deferred audit rows were lost"), uow:
        audit.append(Trail(event="one"))
        audit.append(Trail(event="two"))
        monkeypatch.setattr(sessions._writer, "_factory", _raise_unexpected)

    assert trail_events(engine) == []
    [line] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert line["payload"] == {"error_type": "_UnexpectedError", "lost_count": 2}


def test_append_rejects_a_row_already_buffered(engine: Engine, sessions: StoreSessions) -> None:
    audit = sessions.audit()
    row = Trail(event="once")

    with sessions.unit_of_work():
        audit.append(row)
        with pytest.raises(StoreError, match="already waiting"):
            audit.append(row)

    assert trail_events(engine) == ["once"]


def test_append_rejects_a_second_row_with_a_buffered_primary_key(
    engine: Engine, sessions: StoreSessions, capsys: pytest.CaptureFixture[str]
) -> None:
    audit = sessions.audit()

    with sessions.unit_of_work():
        audit.append(Trail(id=9, event="once"))
        with pytest.raises(StoreError, match="already waiting"):
            audit.append(Trail(id=9, event="once again"))
        audit.append(Trail(event="unkeyed rows are never deduplicated"))
        audit.append(Trail(event="unkeyed rows are never deduplicated"))

    unkeyed = "unkeyed rows are never deduplicated"
    assert trail_events(engine) == ["once", unkeyed, unkeyed]  # by id: 9, then 10 and 11
    assert capsys.readouterr().out == ""


def test_lock_contention_is_store_unavailable(
    make_engine: Callable[..., Engine], db_path: Path, key: str
) -> None:
    engine = make_engine(busy_timeout_ms=SHORT_BUSY_TIMEOUT_MS)
    Base.metadata.create_all(engine)
    sessions = StoreSessions(engine)
    holder = sqlcipher3.dbapi2.connect(str(db_path), isolation_level=None)
    holder.execute(key_statement(key))
    holder.execute("BEGIN IMMEDIATE")  # a second connection now holds the write lock
    try:
        with sessions.unit_of_work() as uow:
            uow.session.add(Note(body="blocked"))
            with pytest.raises(StoreUnavailable):
                uow.commit()
        with pytest.raises(StoreUnavailable):
            sessions.audit().append(Trail(event="blocked"))
    finally:
        holder.execute("ROLLBACK")
        holder.close()

    assert note_count(engine) == 0
    assert trail_events(engine) == []


def test_constraint_violation_is_not_store_unavailable(
    engine: Engine, sessions: StoreSessions
) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))
    with sessions.unit_of_work() as uow:
        uow.session.add(Note(id=1, body="first"))
        uow.commit()

    with sessions.unit_of_work() as uow:
        uow.session.add(Note(id=1, body="clash"))
        with pytest.raises(StoreError) as commit_error:
            uow.commit()
    with pytest.raises(StoreError) as append_error:
        audit.append(Trail(id=7, event="clash"))

    assert not isinstance(commit_error.value, StoreUnavailable)
    assert not isinstance(append_error.value, StoreUnavailable)


def _sessions_whose(
    sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch, **methods: Callable[..., object]
) -> None:
    """Make every audit session of ``sessions`` use ``methods`` over its own, by name."""
    factory = sessions._writer._factory

    def patched() -> Session:
        session = factory()
        for name, make in methods.items():
            monkeypatch.setattr(session, name, make(getattr(session, name)))
        return session

    monkeypatch.setattr(sessions._writer, "_factory", patched)


def _failing_after(real: Callable[..., object]) -> Callable[..., object]:
    """Run ``real``, then fail as a SQLAlchemy error that is not a lock or I/O one."""

    def fail(*args: object, **kwargs: object) -> object:
        real(*args, **kwargs)
        raise SQLAlchemyError

    return fail


def _operational(real: Callable[..., object]) -> Callable[..., object]:
    """Fail as SQLite's lock or I/O error, without running ``real``."""

    def fail(*args: object, **kwargs: object) -> object:
        raise OperationalError("COMMIT", {}, sqlcipher3.dbapi2.OperationalError("disk I/O"))

    return fail


def test_lost_rows_are_reported_after_the_writer_lock_is_released(
    engine: Engine, sessions: StoreSessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[bool] = []
    monkeypatch.setattr(
        "propulse.adapters.store.sessions.report_lost_audit_rows",
        lambda error, lost: held.append(sessions._writer._lock.locked()),
    )
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))

    with pytest.raises(StoreError, match="1 deferred audit row was lost"), sessions.unit_of_work():
        audit.append(Trail(id=7, event="clash"))

    assert held == [False]


def test_a_failed_commit_after_a_failed_row_reports_the_commit(
    engine: Engine,
    sessions: StoreSessions,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))
    _sessions_whose(sessions, monkeypatch, commit=_operational)

    with (
        pytest.raises(StoreError, match="3 deferred audit rows were lost") as caught,
        sessions.unit_of_work(),
    ):
        audit.append(Trail(event="before"))
        audit.append(Trail(id=7, event="duplicate id"))
        audit.append(Trail(event="after"))

    assert trail_events(engine) == ["first"]
    [line] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert line["payload"] == {"error_type": "StoreUnavailable", "lost_count": 3}
    cause = caught.value.__cause__
    assert isinstance(cause, StoreUnavailable)
    assert cause.__notes__ == ["a row had already failed: StoreError"]


def test_a_close_failure_after_a_clean_flush_commits_and_raises_it(
    engine: Engine,
    sessions: StoreSessions,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _sessions_whose(sessions, monkeypatch, close=_failing_after)

    with (
        pytest.raises(StoreError, match="failed to close the audit session"),
        sessions.unit_of_work(),
    ):
        sessions.audit().append(Trail(event="kept"))

    assert trail_events(engine) == ["kept"]
    assert capsys.readouterr().out == ""


def test_a_close_failure_after_a_failed_row_is_noted_on_it(
    engine: Engine,
    sessions: StoreSessions,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audit = sessions.audit()
    audit.append(Trail(id=7, event="first"))
    _sessions_whose(sessions, monkeypatch, close=_failing_after)

    with (
        pytest.raises(StoreError, match="1 deferred audit row was lost") as caught,
        sessions.unit_of_work(),
    ):
        audit.append(Trail(id=7, event="clash"))
        audit.append(Trail(event="kept"))

    assert trail_events(engine) == ["first", "kept"]
    cause = caught.value.__cause__
    assert cause is not None
    assert cause.__notes__ == ["closing the audit session also failed"]
    [line] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert line["payload"] == {"error_type": "StoreError", "lost_count": 1}


def test_a_lock_or_io_failure_on_a_buffered_row_stops_the_batch(
    engine: Engine,
    sessions: StoreSessions,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    flushed: list[str] = []

    def second_row_fails(real: Callable[..., object]) -> Callable[..., object]:
        session: Session = real.__self__  # type: ignore[attr-defined]

        def flush(*args: object, **kwargs: object) -> object:
            flushed.extend(row.event for row in session.new if isinstance(row, Trail))
            if any(isinstance(row, Trail) and row.event == "two" for row in session.new):
                return _operational(real)()
            return real(*args, **kwargs)

        return flush

    _sessions_whose(sessions, monkeypatch, flush=second_row_fails)

    with (
        pytest.raises(StoreError, match="3 deferred audit rows were lost"),
        sessions.unit_of_work(),
    ):
        audit = sessions.audit()
        audit.append(Trail(event="one"))
        audit.append(Trail(event="two"))
        audit.append(Trail(event="three"))

    assert "three" not in flushed  # the batch stopped at the second row
    assert "two" in flushed
    assert trail_events(engine) == []
    [line] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert line["payload"] == {"error_type": "StoreUnavailable", "lost_count": 3}
