"""The copy taken before a pending migration: encrypted, consistent, the three newest kept."""

import os
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, text

from propulse.adapters.store import backup as backup_module
from propulse.adapters.store import backup_before_migration, run_migrations
from propulse.adapters.store.migrate import migration_config
from propulse.ports.errors import StoreBackupFailed, StoreKeyRejected

OLD_REVISION = "0021"
SQLITE_HEADER = b"SQLite format 3\x00"


def _migrate_to(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        command.upgrade(migration_config(connection), revision)


def _version(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())


def _backups(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir() if ".bak" in path.name)


def test_no_database_yet_means_no_backup_and_no_file(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    assert backup_before_migration(make_engine(), db_path) is None

    assert list(db_path.parent.iterdir()) == []


def test_a_database_at_head_is_not_copied(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    engine = make_engine()
    run_migrations(engine)

    assert backup_before_migration(engine, db_path) is None

    assert _backups(db_path.parent) == []


def test_a_pending_migration_is_copied_encrypted_with_the_journal_merged(
    make_engine: Callable[..., Engine], db_path: Path, key: str
) -> None:
    engine = make_engine()
    _migrate_to(engine, OLD_REVISION)  # the engine stays open: the last commit is in the WAL

    backup = backup_before_migration(engine, db_path)

    assert backup == db_path.with_name(f"{db_path.name}.{OLD_REVISION}.bak")
    content = backup.read_bytes()
    assert not content.startswith(SQLITE_HEADER)
    assert b"alembic_version" not in content
    plain = sqlite3.connect(backup)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            plain.execute("SELECT count(*) FROM sqlite_master").fetchall()
    finally:
        plain.close()
    restored = db_path.with_name("restored.db")
    shutil.copyfile(backup, restored)
    assert _version(make_engine(restored, key)) == [OLD_REVISION]
    assert run_migrations(engine) == (OLD_REVISION, "0031")  # the engine is usable afterwards


def test_only_the_three_newest_backups_are_kept(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    engine = make_engine()
    _migrate_to(engine, OLD_REVISION)
    for age, revision in enumerate(["0001", "0002", "0003", "0004"], start=1):
        old = db_path.with_name(f"{db_path.name}.{revision}.bak")
        old.write_bytes(b"older")
        db_path.with_name(f"{old.name}-wal").write_bytes(b"older")
        moment = 1_700_000_000 - age * 60
        os.utime(old, (moment, moment))

    backup_before_migration(engine, db_path)

    assert _backups(db_path.parent) == [
        "propulse.db.0001.bak",
        "propulse.db.0001.bak-wal",
        "propulse.db.0002.bak",
        "propulse.db.0002.bak-wal",
        f"propulse.db.{OLD_REVISION}.bak",
    ]


def test_a_failed_copy_refuses_and_leaves_no_partial_file(
    make_engine: Callable[..., Engine], db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = make_engine()
    _migrate_to(engine, OLD_REVISION)
    real_copy = shutil.copyfile

    def copy_then_fail(source: Path, target: Path) -> None:
        real_copy(source, target)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup_module.shutil, "copyfile", copy_then_fail)

    with pytest.raises(StoreBackupFailed) as raised:
        backup_before_migration(engine, db_path)

    assert str(db_path.parent) not in str(raised.value)
    assert _backups(db_path.parent) == []
    assert _version(engine) == [OLD_REVISION]


def test_a_wrong_key_is_rejected_before_anything_is_copied(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    engine = make_engine()
    _migrate_to(engine, OLD_REVISION)
    engine.dispose()
    before = db_path.read_bytes()

    with pytest.raises(StoreKeyRejected):
        backup_before_migration(make_engine(engine_key="ab" * 32), db_path)

    assert db_path.read_bytes() == before
    assert _backups(db_path.parent) == []


def test_keep_must_be_at_least_one(make_engine: Callable[..., Engine], db_path: Path) -> None:
    with pytest.raises(ValueError, match="keep"):
        backup_before_migration(make_engine(), db_path, keep=0)
