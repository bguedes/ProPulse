"""``settings`` (migration 0012): one JSON document per key, replaced on write (story 2.5)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import StoreSessions, StoreSettings, run_migrations
from propulse.adapters.store.migrate import migration_config
from propulse.ports.errors import StoreError, StoreUnavailable
from tests.integration.store.support import StatementSpy

NOW = datetime(2026, 9, 25, 8, 30, tzinfo=UTC)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def settings(migrated: Engine) -> StoreSettings:
    return StoreSettings(StoreSessions(migrated), clock=lambda: NOW)


def _store(engine: Engine, key: str, value: object) -> None:
    """Put ``value`` under ``key`` directly: the repository only merges objects in."""
    with engine.begin() as connection:
        connection.execute(
            text("INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (:k, :v, 'x')"),
            {"k": key, "v": json.dumps(value)},
        )


def _rows(engine: Engine) -> list[tuple[str, str, str]]:
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT key, value, updated_at FROM settings ORDER BY key"))
        return [(row[0], row[1], row[2]) for row in rows]


def test_the_table_has_the_ad23_columns(migrated: Engine) -> None:
    columns = {column["name"]: column for column in inspect(migrated).get_columns("settings")}

    assert set(columns) == {"key", "value", "updated_at"}
    assert columns["key"]["primary_key"] == 1
    assert columns["value"]["nullable"] is False
    assert columns["updated_at"]["nullable"] is False


def test_an_unknown_key_reads_as_none(settings: StoreSettings) -> None:
    assert settings.read("ui") is None


def test_a_document_round_trips_as_json(settings: StoreSettings, migrated: Engine) -> None:
    settings.update("ui", {"theme": "lamplight"})

    assert settings.read("ui") == {"theme": "lamplight"}
    assert _rows(migrated) == [("ui", '{"theme":"lamplight"}', "2026-09-25T08:30:00.000Z")]


def test_an_update_touches_only_its_key(settings: StoreSettings, migrated: Engine) -> None:
    settings.update("ui", {"theme": "lamplight"})
    _store(migrated, "other", [1, 2])

    settings.update("ui", {"theme": "daylight"})

    assert settings.read("ui") == {"theme": "daylight"}
    assert settings.read("other") == [1, 2]
    assert [row[0] for row in _rows(migrated)] == ["other", "ui"]


def test_an_update_merges_into_the_stored_object(settings: StoreSettings, migrated: Engine) -> None:
    _store(migrated, "ui", {"theme": "daylight", "later": [1]})

    previous, stored = settings.update("ui", {"theme": "lamplight"})

    assert previous == {"theme": "daylight", "later": [1]}
    assert stored == {"theme": "lamplight", "later": [1]}
    assert settings.read("ui") == stored
    assert _rows(migrated)[0][2] == "2026-09-25T08:30:00.000Z"


def test_an_update_of_a_missing_key_stores_the_patch(settings: StoreSettings) -> None:
    assert settings.update("ui", {"theme": "daylight"}) == (None, {"theme": "daylight"})
    assert settings.read("ui") == {"theme": "daylight"}


@pytest.mark.parametrize("stored", [[1], "daylight", 3, None])
def test_an_update_replaces_a_document_that_is_not_an_object(
    settings: StoreSettings, migrated: Engine, stored: object
) -> None:
    _store(migrated, "ui", stored)

    previous, merged = settings.update("ui", {"theme": "lamplight"})

    assert previous == stored
    assert merged == {"theme": "lamplight"}
    assert settings.read("ui") == {"theme": "lamplight"}


def test_an_update_takes_the_write_lock_on_entry(
    make_engine: Callable[..., Engine], spy: StatementSpy
) -> None:
    engine = make_engine()
    run_migrations(engine)
    settings = StoreSettings(StoreSessions(engine))
    before = len(_begins(spy))

    settings.update("ui", {"theme": "daylight"})

    assert _begins(spy)[before:][0] == "BEGIN IMMEDIATE"
    settings.read("ui")  # a read keeps the plain, deferred transaction
    assert _begins(spy)[-1] == "BEGIN"


def _begins(spy: StatementSpy) -> list[str]:
    return [s for c in spy.connections for s in c if s.startswith("BEGIN")]


@pytest.mark.parametrize("call", ["read", "update"])
def test_an_unusable_store_is_unavailable(make_engine: Callable[..., Engine], call: str) -> None:
    unmigrated = StoreSettings(StoreSessions(make_engine()))  # never migrated: no settings table

    with pytest.raises(StoreUnavailable):
        if call == "read":
            unmigrated.read("ui")
        else:
            unmigrated.update("ui", {"theme": "daylight"})


def test_the_value_must_be_json(migrated: Engine) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("INSERT INTO settings (key, value, updated_at) VALUES ('ui', 'not json', 'x')")
        )


def test_a_row_that_is_not_json_is_a_store_error(settings: StoreSettings, migrated: Engine) -> None:
    settings.update("ui", {"theme": "daylight"})
    with migrated.begin() as connection:
        connection.execute(text("PRAGMA ignore_check_constraints = ON"))
        connection.execute(text("UPDATE settings SET value = 'not json' WHERE key = 'ui'"))
        connection.execute(text("PRAGMA ignore_check_constraints = OFF"))

    with pytest.raises(StoreError, match="could not be read back"):
        settings.read("ui")


def test_the_0012_downgrade_refuses_while_a_setting_is_stored(
    migrated: Engine, settings: StoreSettings
) -> None:
    settings.update("ui", {"theme": "daylight"})

    with migrated.begin() as connection, pytest.raises(RuntimeError, match="settings holds rows"):
        command.downgrade(migration_config(connection), "0011")


def test_the_0012_downgrade_drops_the_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0011")

    assert "settings" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0011", "0032")
