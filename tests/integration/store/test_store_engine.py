"""The keyed engine: every connection is keyed first, WAL holds, and nothing is readable."""

import secrets
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy import Engine

import propulse.adapters.store.engine as store_engine
from propulse.adapters.store import build_engine
from propulse.adapters.store.engine import BUSY_TIMEOUT_MS
from propulse.config import settings
from propulse.ports.errors import StoreError, StoreKeyRejected, StoreUnavailable
from tests.integration.store.support import (
    MARKER,
    Base,
    StatementSpy,
    is_key_pragma,
    note_bodies,
    write_note,
)

RECYCLE_AGE_SECONDS = 0.05


def _assert_keyed_first(spy: StatementSpy, key: str) -> None:
    for statements in spy.connections:
        assert statements[0] == f"PRAGMA key = \"x'{key}'\""
        assert not any(is_key_pragma(statement) for statement in statements[1:])


def test_first_statement_on_a_new_connection_is_the_key(
    spy: StatementSpy, make_engine: Callable[..., Engine], key: str
) -> None:
    engine = make_engine()

    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT 1")

    assert len(spy.connections) == 1
    _assert_keyed_first(spy, key)


def test_raw_key_then_pinned_cipher_parameters(
    spy: StatementSpy, make_engine: Callable[..., Engine], key: str
) -> None:
    engine = make_engine()

    with engine.connect():
        pass

    assert spy.connections[0][:2] == [
        f"PRAGMA key = \"x'{key}'\"",
        "PRAGMA cipher_compatibility = 4",
    ]


def test_connection_setup_runs_in_order(
    spy: StatementSpy, make_engine: Callable[..., Engine]
) -> None:
    engine = make_engine()

    with engine.connect():
        pass

    setup = [statement.strip() for statement in spy.connections[0][2:7]]
    assert setup == [
        "PRAGMA cipher_log_level = NONE",
        f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}",
        "SELECT count(*) FROM sqlite_master",
        "PRAGMA journal_mode=WAL",
        "PRAGMA foreign_keys=ON",
    ]


def test_invalidated_connection_is_replaced_by_a_keyed_one(
    spy: StatementSpy, make_engine: Callable[..., Engine], key: str
) -> None:
    engine = make_engine()

    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT 1")
        connection.invalidate()
    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT 1")

    assert len(spy.connections) == 2
    _assert_keyed_first(spy, key)


def test_recycled_connection_is_replaced_by_a_keyed_one(
    spy: StatementSpy, make_engine: Callable[..., Engine], key: str
) -> None:
    engine = make_engine()
    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT 1")

    engine.pool._recycle = 0  # the pooled connection is now older than the recycle age
    time.sleep(RECYCLE_AGE_SECONDS)
    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT 1")

    assert len(spy.connections) == 2
    _assert_keyed_first(spy, key)


def test_disposed_pool_reconnects_keyed(
    spy: StatementSpy, make_engine: Callable[..., Engine], key: str
) -> None:
    engine = make_engine()
    with engine.connect():
        pass

    engine.dispose()
    with engine.connect():
        pass

    assert len(spy.connections) == 2
    _assert_keyed_first(spy, key)


def test_a_wrong_key_writes_nothing_on_stderr(
    make_engine: Callable[..., Engine], db_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    make_engine().connect().close()
    other_key = secrets.token_hex(32)
    capfd.readouterr()

    with pytest.raises(StoreKeyRejected):
        make_engine(db_path, other_key).connect()

    captured = capfd.readouterr()
    assert captured.err == ""
    assert captured.out == ""


def test_the_engine_uses_the_settings_key_pattern() -> None:
    assert store_engine.DB_KEY_PATTERN is settings.DB_KEY_PATTERN
    assert not hasattr(store_engine, "KEY_PATTERN")


def test_journal_mode_is_wal_on_a_fresh_file(make_engine: Callable[..., Engine]) -> None:
    engine = make_engine()

    with engine.connect() as connection:
        mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()

    assert mode == "wal"


def test_foreign_keys_are_on(make_engine: Callable[..., Engine]) -> None:
    engine = make_engine()

    with engine.connect() as connection:
        enabled = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()

    assert enabled == 1


def test_wal_refusal_raises_store_unavailable() -> None:
    # An in-memory database cannot use WAL: journal_mode answers "memory".
    engine = build_engine(Path(":memory:"), secrets.token_hex(32))
    try:
        with pytest.raises(StoreUnavailable, match="WAL"):
            engine.connect()
    finally:
        engine.dispose()


def test_unopenable_file_raises_store_unavailable_without_its_path(
    tmp_path: Path, key: str
) -> None:
    missing = tmp_path / "missing-dir" / "propulse.db"
    engine = build_engine(missing, key)
    try:
        with pytest.raises(StoreUnavailable) as caught:
            engine.connect()
    finally:
        engine.dispose()

    message = str(caught.value)
    assert "missing-dir" not in message
    assert str(tmp_path) not in message


def test_path_with_url_syntax_characters_round_trips(
    tmp_path: Path, make_engine: Callable[..., Engine]
) -> None:
    folder = tmp_path / "cv#2 100%"
    folder.mkdir()
    path = folder / "propulse#main.db"
    engine = make_engine(path)
    Base.metadata.create_all(engine)

    write_note(engine, "kept")
    engine.dispose()

    assert path.is_file()
    assert note_bodies(make_engine(path)) == ["kept"]


def test_negative_busy_timeout_is_rejected(db_path: Path, key: str) -> None:
    with pytest.raises(ValueError, match="busy_timeout_ms"):
        build_engine(db_path, key, busy_timeout_ms=-1)


def test_reopen_with_the_same_key_reads_back(
    engine: Engine, make_engine: Callable[..., Engine]
) -> None:
    write_note(engine, "written before reopening")
    engine.dispose()

    reopened = make_engine()

    assert note_bodies(reopened) == ["written before reopening"]


def test_wrong_key_is_rejected_on_first_connect(
    engine: Engine, make_engine: Callable[..., Engine], key: str, db_path: Path
) -> None:
    write_note(engine, "secret")
    engine.dispose()
    wrong = secrets.token_hex(32)

    with pytest.raises(StoreKeyRejected) as caught:
        make_engine(engine_key=wrong).connect()

    message = str(caught.value)
    assert wrong not in message
    assert wrong.upper() not in message
    assert key not in message
    assert db_path.name not in message


@pytest.mark.parametrize("bad_key", ["", "abc", "g" * 64, "a" * 63, "a" * 65, "x'" + "a" * 62])
def test_malformed_key_is_rejected_without_echoing_it(bad_key: str, db_path: Path) -> None:
    with pytest.raises(StoreKeyRejected) as caught:
        build_engine(db_path, bad_key)

    assert not bad_key or bad_key not in str(caught.value)
    assert not db_path.exists()


def test_non_sqlcipher_file_is_rejected(tmp_path: Path, key: str) -> None:
    plain = tmp_path / "plain.db"
    with sqlite3.connect(plain) as connection:
        connection.execute("CREATE TABLE t (x TEXT)")
    connection.close()
    engine = build_engine(plain, key)
    try:
        with pytest.raises(StoreKeyRejected):
            engine.connect()
    finally:
        engine.dispose()


def test_plain_sqlite_client_cannot_open_the_file(engine: Engine, db_path: Path) -> None:
    write_note(engine, "anything")
    engine.dispose()

    connection = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.DatabaseError, match="file is not a database"):
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    finally:
        connection.close()


def test_marker_is_absent_from_the_database_and_its_wal_files(
    engine: Engine, db_path: Path
) -> None:
    write_note(engine, MARKER)
    needle = MARKER.encode("utf-8")
    needle_utf16 = MARKER.encode("utf-16-le")

    with engine.connect():  # keep the WAL and shared-memory files alive while scanning
        files = [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]
        contents = {path.name: path.read_bytes() for path in files if path.exists()}

    assert set(contents) == {db_path.name, f"{db_path.name}-wal", f"{db_path.name}-shm"}
    for name, data in contents.items():
        assert needle not in data, name
        assert needle_utf16 not in data, name


def test_store_errors_share_a_base() -> None:
    assert issubclass(StoreKeyRejected, StoreError)
    assert issubclass(StoreUnavailable, StoreError)
