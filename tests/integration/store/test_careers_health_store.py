"""The careers health store (story 8.5): append-only rows, and which sources are degraded now."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import StoreCareersHealth, StoreSessions, run_migrations
from propulse.adapters.store.append_only import (
    CAREERS_HEALTH_DELETE_REJECTED,
    CAREERS_HEALTH_REPLACE_REJECTED,
    CAREERS_HEALTH_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.careers import (
    NO_POSTING_URLS,
    WRONG_SHAPE,
    DegradedSource,
    HealthChange,
    HealthObservation,
    HealthSource,
    HealthStatus,
)
from propulse.ports.errors import CareersHealthAppendOnlyViolation, StoreError, StoreUnavailable

AT = datetime(2026, 10, 3, 7, 0, tzinfo=UTC)
KEY = "a" * 16


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


def _ticks() -> Callable[[], datetime]:
    """A clock one minute later on each call."""
    moments: Iterator[datetime] = (AT + timedelta(minutes=n) for n in range(10_000))
    return lambda: next(moments)


@pytest.fixture
def health(migrated: Engine) -> StoreCareersHealth:
    return StoreCareersHealth(StoreSessions(migrated), clock=_ticks())


def _seen(
    employer: str = "Thales",
    source: HealthSource = HealthSource.SITEMAP,
    cause: str | None = NO_POSTING_URLS,
) -> HealthObservation:
    status = HealthStatus.OK if cause is None else HealthStatus.DEGRADED
    return HealthObservation(employer, source, status, cause, KEY)


def test_a_degraded_source_is_listed_with_the_start_of_its_streak(
    health: StoreCareersHealth,
) -> None:
    assert health.add(_seen(cause=None)) == HealthChange()
    assert health.add(_seen()) == HealthChange(opened=True)  # 07:01, opens the streak
    assert health.add(_seen(cause=WRONG_SHAPE)) == HealthChange()  # 07:02, the same streak

    assert health.degraded_now() == [
        DegradedSource("Thales", HealthSource.SITEMAP, WRONG_SHAPE, "2026-10-03T07:01:00.000Z")
    ]


def test_a_later_ok_clears_it_and_a_new_degraded_opens_a_new_streak(
    health: StoreCareersHealth,
) -> None:
    health.add(_seen(cause=None))  # 07:00
    health.add(_seen())  # 07:01
    health.add(_seen())  # 07:02

    closed = health.add(_seen(cause=None))  # 07:03

    assert closed == HealthChange(recovered_since="2026-10-03T07:01:00.000Z")
    assert health.degraded_now() == []
    assert health.add(_seen(cause=None)) == HealthChange()  # nothing more to close
    assert health.add(_seen()) == HealthChange(opened=True)
    assert [entry.since for entry in health.degraded_now()] == ["2026-10-03T07:05:00.000Z"]


def test_the_latest_status_of_a_source(health: StoreCareersHealth) -> None:
    assert health.latest_status("Thales", HealthSource.DETAIL) is None

    health.add(_seen(source=HealthSource.DETAIL, cause="posting_unparseable"))

    assert health.latest_status("Thales", HealthSource.DETAIL) is HealthStatus.DEGRADED
    assert health.latest_status("Thales", HealthSource.SITEMAP) is None


def test_each_employer_source_has_its_own_health(health: StoreCareersHealth) -> None:
    health.add(_seen("Accenture", HealthSource.SITEMAP, None))
    health.add(_seen("Accenture", HealthSource.CXS, "no_parsed_postings"))
    health.add(_seen("BCG", HealthSource.DETAIL, "posting_unparseable"))
    health.add(_seen("BCG", HealthSource.SITEMAP, None))

    assert [(e.employer, e.source) for e in health.degraded_now()] == [
        ("Accenture", HealthSource.CXS),
        ("BCG", HealthSource.DETAIL),
    ]


def test_an_empty_table_has_nothing_degraded(health: StoreCareersHealth) -> None:
    assert health.degraded_now() == []


@pytest.mark.parametrize(
    "observation",
    [
        HealthObservation("Thales", HealthSource.SITEMAP, HealthStatus.DEGRADED, None, KEY),
        HealthObservation("Thales", HealthSource.SITEMAP, HealthStatus.OK, WRONG_SHAPE, KEY),
    ],
)
def test_an_observation_without_its_cause_rule_is_refused(
    health: StoreCareersHealth, observation: HealthObservation
) -> None:
    with pytest.raises(ValueError, match="cause"):
        health.add(observation)


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("UPDATE careers_health SET status = 'ok', cause = NULL", CAREERS_HEALTH_UPDATE_REJECTED),
        ("DELETE FROM careers_health", CAREERS_HEALTH_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO careers_health SELECT * FROM careers_health",
            CAREERS_HEALTH_REPLACE_REJECTED,
        ),
    ],
)
def test_the_store_refuses_to_change_an_observation(
    health: StoreCareersHealth, migrated: Engine, statement: str, expected: str
) -> None:
    health.add(_seen())

    with pytest.raises(CareersHealthAppendOnlyViolation) as raised, migrated.begin() as c:
        c.execute(text(statement))

    assert str(raised.value) == expected
    assert len(health.degraded_now()) == 1


@pytest.mark.parametrize(
    ("source", "status", "cause", "constraint"),
    [
        ("'page'", "'ok'", "NULL", "ck_careers_health_source"),
        ("'sitemap'", "'broken'", "'x'", "ck_careers_health_status"),
        ("'sitemap'", "'degraded'", "NULL", "ck_careers_health_cause"),
        ("'sitemap'", "'ok'", "'x'", "ck_careers_health_cause"),
    ],
)
def test_the_schema_holds_its_constraints(  # noqa: PLR0913 - one value per column
    health: StoreCareersHealth,
    migrated: Engine,
    source: str,
    status: str,
    cause: str,
    constraint: str,
) -> None:
    health.add(_seen())
    statement = (
        f"INSERT INTO careers_health SELECT 'y', employer, {source}, {status}, {cause}, "  # noqa: S608 - test literals
        "run_key, observed_at FROM careers_health"
    )

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(text(statement))


@pytest.mark.parametrize("call", ["add", "degraded_now", "latest_status"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], tmp_path: Path, call: str
) -> None:
    fresh = StoreCareersHealth(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(_seen())
        elif call == "latest_status":
            fresh.latest_status("Thales", HealthSource.SITEMAP)
        else:
            fresh.degraded_now()


def test_an_unreadable_row_is_a_store_error(health: StoreCareersHealth, migrated: Engine) -> None:
    health.add(_seen())
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER careers_health_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE careers_health SET source = 'page'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        health.degraded_now()


def test_the_0026_downgrade_refuses_while_an_observation_is_stored(
    health: StoreCareersHealth, migrated: Engine
) -> None:
    health.add(_seen())

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0025")

    assert "careers_health" in inspect(migrated).get_table_names()


def test_the_0026_downgrade_drops_the_empty_table_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0025")

    assert "careers_health" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0025", "0031")


def test_an_unreadable_status_is_a_store_error(
    health: StoreCareersHealth, migrated: Engine
) -> None:
    health.add(_seen())
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER careers_health_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE careers_health SET status = 'broken'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        health.latest_status("Thales", HealthSource.SITEMAP)
