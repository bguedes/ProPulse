"""``schema_state``: the store's revision against this app's head, read without writing."""

from collections.abc import Callable
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, text

from propulse.adapters.store import run_migrations, schema_state
from propulse.adapters.store.migrate import migration_config
from propulse.ports.errors import StoreError, StoreKeyRejected, StoreUnavailable


def _upgrade_to(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        command.upgrade(migration_config(connection), revision)


def test_a_migrated_store_is_at_head(make_engine: Callable[..., Engine]) -> None:
    engine = make_engine()
    run_migrations(engine)

    assert schema_state(make_engine(read_only=True)) == "at_head"


def test_an_empty_store_is_behind(make_engine: Callable[..., Engine]) -> None:
    engine = make_engine()
    engine.connect().close()

    assert schema_state(make_engine(read_only=True)) == "behind"


@pytest.mark.parametrize("revision", ["0001", "0002"])
def test_an_older_known_revision_is_behind(
    make_engine: Callable[..., Engine], revision: str
) -> None:
    _upgrade_to(make_engine(), revision)

    assert schema_state(make_engine(read_only=True)) == "behind"


def test_a_revision_unknown_to_this_app_is_ahead(make_engine: Callable[..., Engine]) -> None:
    engine = make_engine()
    run_migrations(engine)
    with engine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = '9999'"))

    assert schema_state(make_engine(read_only=True)) == "ahead"


def test_reading_the_state_writes_nothing(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    _upgrade_to(make_engine(), "0001")
    before = db_path.read_bytes()

    schema_state(make_engine(read_only=True))

    assert db_path.read_bytes() == before


def test_a_wrong_key_is_rejected(make_engine: Callable[..., Engine]) -> None:
    run_migrations(make_engine())

    with pytest.raises(StoreKeyRejected):
        schema_state(make_engine(engine_key="ab" * 32, read_only=True))


def test_an_unreadable_file_is_unavailable(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    with pytest.raises(StoreUnavailable):
        schema_state(make_engine(path=tmp_path / "missing" / "propulse.db", read_only=True))


def test_a_broken_script_directory_is_a_store_error(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    run_migrations(make_engine())

    with pytest.raises(StoreError):
        schema_state(make_engine(read_only=True), script_location=tmp_path / "no-scripts")
