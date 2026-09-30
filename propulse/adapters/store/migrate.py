"""Boot-time schema migrations on the one keyed engine (AD-22).

The Alembic configuration is built here, in code, and carries the keyed connection to
``migrations/env.py``; no URL and no second engine are ever involved. There is no separate
migration command: :func:`run_migrations` is called by the composition root at boot.
"""

from pathlib import Path
from typing import Final, Literal

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError
from alembic.util.exc import CommandError
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import OperationalError

from propulse.ports.errors import StoreError, StoreMigrationFailed, StoreUnavailable

MIGRATIONS_DIR: Final = Path(__file__).resolve().parent / "migrations"
HEAD: Final = "head"
CONNECTION_ATTRIBUTE: Final = "connection"
_FAILED: Final = "the schema migration failed"
_READ_FAILED: Final = "the schema revision could not be read"
# The SQLite result codes that mean the file or its directory is at fault, not a revision.
_UNAVAILABLE_CODES: Final = frozenset(
    {
        "SQLITE_BUSY",
        "SQLITE_CANTOPEN",
        "SQLITE_FULL",
        "SQLITE_IOERR",
        "SQLITE_LOCKED",
        "SQLITE_NOTADB",
        "SQLITE_PERM",
        "SQLITE_READONLY",
    }
)

type SchemaState = Literal["at_head", "behind", "ahead"]


def migration_config(connection: Connection, script_location: Path = MIGRATIONS_DIR) -> Config:
    """Build the Alembic configuration in code, with the keyed connection injected.

    Args:
        connection: A connection from the keyed engine, already in a transaction.
        script_location: The migrations directory; the store's own by default.

    Returns:
        A configuration with no URL, whose ``env.py`` runs on ``connection``.
    """
    config = Config()
    config.set_main_option("script_location", str(script_location))
    config.set_main_option("path_separator", "os")
    config.attributes[CONNECTION_ATTRIBUTE] = connection
    return config


def _current_revision(connection: Connection) -> str | None:
    """Read the schema revision on ``connection``; ``None`` before the first migration."""
    return MigrationContext.configure(connection).get_current_revision()


def _is_unavailable(error: OperationalError) -> bool:
    """Whether the driver error names the file or its directory, rather than a revision."""
    name = str(getattr(error.orig, "sqlite_errorname", ""))
    return "_".join(name.split("_")[:2]) in _UNAVAILABLE_CODES  # SQLITE_IOERR_WRITE: IOERR


def run_migrations(
    engine: Engine, *, script_location: Path = MIGRATIONS_DIR
) -> tuple[str | None, str | None]:
    """Upgrade the store's schema to ``head`` inside one ``engine.begin()`` block.

    Args:
        engine: The keyed engine from :func:`propulse.adapters.store.engine.build_engine`.
        script_location: The migrations directory; the store's own by default.

    Returns:
        ``(from_revision, to_revision)``, read on the migrating connection before and after
        the upgrade; ``from_revision`` is ``None`` on a fresh database.

    Raises:
        StoreKeyRejected: The key does not open the database.
        StoreUnavailable: The database file cannot be opened, read or written.
        StoreMigrationFailed: Any other failure, from Alembic, SQLAlchemy or a revision
            itself (a missing table, a bad statement); nothing was committed.
    """
    try:
        with engine.begin() as connection:
            from_revision = _current_revision(connection)
            command.upgrade(migration_config(connection, script_location), HEAD)
            to_revision = _current_revision(connection)
    except StoreError:
        raise
    except OperationalError as err:
        if _is_unavailable(err):
            raise StoreUnavailable(_FAILED) from err
        raise StoreMigrationFailed(_FAILED) from err
    except Exception as err:  # Alembic, SQLAlchemy, or anything a revision itself raises
        raise StoreMigrationFailed(_FAILED) from err
    return from_revision, to_revision


def schema_state(engine: Engine, *, script_location: Path = MIGRATIONS_DIR) -> SchemaState:
    """Compare the store's revision with this app's head, without changing anything.

    Works on a ``read_only`` engine: it only reads ``alembic_version``.

    Args:
        engine: A keyed engine, read-only or not.
        script_location: The migrations directory; the store's own by default.

    Returns:
        ``at_head``; ``behind`` when the store is unmigrated or at an older revision this app
        knows; ``ahead`` when its revision is unknown to this app, so a newer app wrote it.

    Raises:
        StoreKeyRejected: The key does not open the database.
        StoreUnavailable: The database file cannot be opened or read.
        StoreError: Any other failure.
    """
    try:
        with engine.connect() as connection:
            script = ScriptDirectory.from_config(migration_config(connection, script_location))
            current = _current_revision(connection)
            heads = script.get_heads()
            if current is not None and heads == [current]:
                return "at_head"
            if current is None:
                return "behind"
            try:
                known = script.get_revision(current) is not None
            except (ResolutionError, CommandError):  # alembic wraps the former
                known = False
            return "behind" if known else "ahead"
    except StoreError:
        raise
    except OperationalError as err:
        raise StoreUnavailable(_READ_FAILED) from err
    except Exception as err:  # Alembic or SQLAlchemy
        raise StoreError(_READ_FAILED) from err
