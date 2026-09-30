"""A copy of the encrypted database before a pending schema migration (BH7).

When the store's revision is behind this app's head, :func:`backup_before_migration` copies
``propulse.db`` to ``propulse.db.<revision>.bak`` beside it, so a migration that goes wrong
can be undone by hand. The WAL is checkpointed into the main file and every pooled connection
is closed first, so no connection writes while the bytes are copied; a ``-wal`` or ``-shm``
file still present is copied too, as ``<backup>-wal`` and ``<backup>-shm``. The copy is of
the SQLCipher file itself: it stays encrypted under the same key, and no plaintext copy is
ever made. Only the three newest backups are kept.
"""

import os
import shutil
from pathlib import Path
from typing import Final

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from propulse.adapters.store.migrate import MIGRATIONS_DIR, migration_config
from propulse.ports.errors import StoreBackupFailed, StoreError, StoreUnavailable

BACKUPS_KEPT: Final = 3
BACKUP_SUFFIX: Final = ".bak"
SIDE_SUFFIXES: Final = ("-wal", "-shm")
CHECKPOINT_SQL: Final = "PRAGMA wal_checkpoint(TRUNCATE)"
_PARTIAL_SUFFIX: Final = ".partial"
_READ_FAILED: Final = "the schema revision could not be read"
_CHECKPOINT_FAILED: Final = "the database journal could not be merged before the backup"
_COPY_FAILED: Final = "the database could not be backed up before its migration"
_PRUNE_FAILED: Final = "an older database backup could not be removed"


def _pending_revision(engine: Engine, script_location: Path) -> str | None:
    """The store's revision when it is not this app's head (older, or unknown), else ``None``.

    A fresh database (no revision yet) holds nothing to lose, and one at head needs no
    migration; both return ``None``.

    Raises:
        StoreKeyRejected: The key does not open the database.
        StoreUnavailable: The database file cannot be opened or read.
        StoreError: Any other failure.
    """
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
            heads = ScriptDirectory.from_config(
                migration_config(connection, script_location)
            ).get_heads()
    except StoreError:
        raise
    except OperationalError as err:
        raise StoreUnavailable(_READ_FAILED) from err
    except Exception as err:  # Alembic or SQLAlchemy
        raise StoreError(_READ_FAILED) from err
    if current is None or heads == [current]:
        return None
    return current


def _checkpoint(engine: Engine) -> None:
    """Merge the WAL into the main file, then close every pooled connection.

    Raises:
        StoreBackupFailed: The checkpoint failed, or another connection kept it from finishing.
    """
    engine.dispose()
    try:
        connection = engine.raw_connection()
        try:
            cursor = connection.cursor()
            cursor.execute(CHECKPOINT_SQL)
            row = cursor.fetchone()
            cursor.close()
        finally:
            connection.close()
    except Exception as err:  # a store error, or the driver's own: sqlcipher3 is untyped
        raise StoreBackupFailed(_CHECKPOINT_FAILED) from err
    finally:
        engine.dispose()
    if row is None or row[0] != 0:  # busy: another connection still reads the journal
        raise StoreBackupFailed(_CHECKPOINT_FAILED)


def _copy(source: Path, target: Path) -> None:
    """Copy ``source`` to ``target`` through a partial file, so a torn copy never has its name.

    Raises:
        OSError: The copy failed; the partial file is removed.
    """
    partial = target.with_name(target.name + _PARTIAL_SUFFIX)
    try:
        shutil.copyfile(source, partial)  # the copy's mtime is now: it orders the backups
        os.replace(partial, target)
    except OSError:
        partial.unlink(missing_ok=True)
        raise


def _prune(db_path: Path, keep: int) -> None:
    """Remove all but the ``keep`` newest backups of ``db_path``, side files included.

    Raises:
        OSError: A backup could not be listed or removed.
    """
    backups = sorted(
        db_path.parent.glob(f"{db_path.name}.*{BACKUP_SUFFIX}"),
        key=lambda path: (path.stat().st_mtime_ns, path.name),
        reverse=True,
    )
    for backup in backups[keep:]:
        for suffix in ("", *SIDE_SUFFIXES):
            backup.with_name(backup.name + suffix).unlink(missing_ok=True)


def backup_before_migration(
    engine: Engine,
    db_path: Path,
    *,
    script_location: Path = MIGRATIONS_DIR,
    keep: int = BACKUPS_KEPT,
) -> Path | None:
    """Copy the database beside itself when a migration is pending, keeping the newest few.

    Call it at boot, before :func:`propulse.adapters.store.migrate.run_migrations`, while
    nothing else uses ``engine``: its pooled connections are closed for the copy.

    Args:
        engine: The keyed engine on ``db_path``.
        db_path: The database file.
        script_location: The migrations directory; the store's own by default.
        keep: How many backups to keep, the newest first; at least 1.

    Returns:
        The backup's path, or ``None`` when there is no database yet, or it is at head.

    Raises:
        StoreKeyRejected: The key does not open the database.
        StoreUnavailable: The database file cannot be opened or read.
        StoreBackupFailed: The copy, or the removal of an older backup, failed; the caller
            must not migrate.
        StoreError: Any other failure while reading the revision.
        ValueError: ``keep`` is below 1.
    """
    if keep < 1:
        raise ValueError("keep must be at least 1")
    if not db_path.is_file():
        return None
    revision = _pending_revision(engine, script_location)
    if revision is None:
        return None
    _checkpoint(engine)
    target = db_path.with_name(f"{db_path.name}.{revision}{BACKUP_SUFFIX}")
    try:
        for suffix in ("", *SIDE_SUFFIXES):
            source = db_path.with_name(db_path.name + suffix)
            copy = target.with_name(target.name + suffix)
            if suffix and not source.exists():
                copy.unlink(missing_ok=True)  # no stale side file beside a newer copy
                continue
            _copy(source, copy)
    except OSError as err:
        raise StoreBackupFailed(_COPY_FAILED) from err
    try:
        _prune(db_path, keep)
    except OSError as err:
        raise StoreBackupFailed(_PRUNE_FAILED) from err
    return target
