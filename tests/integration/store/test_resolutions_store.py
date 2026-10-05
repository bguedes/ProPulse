"""The resolution attempts store (story 8.3b): one unit of work, append-only rows."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import StoreOffers, StoreResolutions, StoreSessions, run_migrations
from propulse.adapters.store.append_only import (
    RESOLUTION_ATTEMPTS_DELETE_REJECTED,
    RESOLUTION_ATTEMPTS_REPLACE_REJECTED,
    RESOLUTION_ATTEMPTS_UPDATE_REJECTED,
    RESOLUTION_CANDIDATES_DELETE_REJECTED,
    RESOLUTION_CANDIDATES_REPLACE_REJECTED,
    RESOLUTION_CANDIDATES_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionStatus,
    resolution_input_hash,
    resolution_run_key,
)
from propulse.ports.errors import ResolutionsAppendOnlyViolation, StoreError, StoreUnavailable

AT = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)
CANDIDATES = (
    Candidate(1, "Architecte IA", None, "https://careers.thalesgroup.com/fr/fr/job/1/a", 1000),
    Candidate(2, "Architecte IA Senior", "Toulouse", "https://careers.thalesgroup.com/2", 400),
)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def resolutions(sessions: StoreSessions) -> StoreResolutions:
    return StoreResolutions(sessions, clock=lambda: AT)


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="snippet",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


def _attempt(
    offer: Offer,
    status: ResolutionStatus = ResolutionStatus.CANDIDATES_FOUND,
    run_key: str | None = None,
) -> NewResolutionAttempt:
    return NewResolutionAttempt(
        offer_id=offer.id,
        run_key=run_key or resolution_run_key(offer),
        input_hash=resolution_input_hash(offer),
        employer="Thales",
        status=status,
        cause=None,
        postings_seen=12,
    )


def test_an_attempt_and_its_candidates_round_trip(
    resolutions: StoreResolutions, offer: Offer
) -> None:
    stored = resolutions.add_attempt(_attempt(offer), CANDIDATES)

    assert stored.created_at == "2026-10-02T06:00:00.000Z"
    assert stored.candidates == CANDIDATES
    assert resolutions.latest_for_offer(offer.id) == stored
    assert resolutions.exists(resolution_run_key(offer))
    assert not resolutions.exists("0" * 16)


def test_an_attempt_without_candidates_round_trips(
    resolutions: StoreResolutions, offer: Offer
) -> None:
    attempt = NewResolutionAttempt(
        offer_id=offer.id,
        run_key=resolution_run_key(offer),
        input_hash=resolution_input_hash(offer),
        employer="Thales",
        status=ResolutionStatus.EMPLOYER_UNREACHABLE,
        cause="robots_unavailable",
        postings_seen=0,
    )

    stored = resolutions.add_attempt(attempt, ())

    latest = resolutions.latest_for_offer(offer.id)
    assert latest == stored
    assert latest is not None
    assert (latest.status, latest.cause, latest.candidates) == (
        ResolutionStatus.EMPLOYER_UNREACHABLE,
        "robots_unavailable",
        (),
    )


def test_the_latest_attempt_is_the_last_written(
    resolutions: StoreResolutions, offer: Offer
) -> None:
    resolutions.add_attempt(_attempt(offer, run_key="1" * 16), CANDIDATES)
    second = resolutions.add_attempt(
        _attempt(offer, ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE, "2" * 16), ()
    )

    assert resolutions.latest_for_offer(offer.id) == second
    assert resolutions.latest_for_offer(uuid7()) is None


def test_a_run_key_is_stored_once(
    resolutions: StoreResolutions, offer: Offer, migrated: Engine
) -> None:
    resolutions.add_attempt(_attempt(offer), CANDIDATES)

    with pytest.raises(StoreError):
        resolutions.add_attempt(_attempt(offer), CANDIDATES)

    with migrated.connect() as connection:
        attempts = connection.execute(text("SELECT count(*) FROM resolution_attempts")).scalar()
        candidates = connection.execute(text("SELECT count(*) FROM resolution_candidates")).scalar()
    assert (attempts, candidates) == (1, 2)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE resolution_attempts SET status = 'employer_unreachable'", "update_a"),
        ("DELETE FROM resolution_attempts", "delete_a"),
        (
            "INSERT OR REPLACE INTO resolution_attempts SELECT * FROM resolution_attempts",
            "replace_a",
        ),
        ("UPDATE resolution_candidates SET similarity = 0", "update_c"),
        ("DELETE FROM resolution_candidates", "delete_c"),
        (
            "INSERT OR REPLACE INTO resolution_candidates SELECT * FROM resolution_candidates",
            "replace_c",
        ),
    ],
)
def test_the_store_refuses_to_change_a_row(
    resolutions: StoreResolutions,
    offer: Offer,
    migrated: Engine,
    statement: str,
    message: str,
) -> None:
    expected = {
        "update_a": RESOLUTION_ATTEMPTS_UPDATE_REJECTED,
        "delete_a": RESOLUTION_ATTEMPTS_DELETE_REJECTED,
        "replace_a": RESOLUTION_ATTEMPTS_REPLACE_REJECTED,
        "update_c": RESOLUTION_CANDIDATES_UPDATE_REJECTED,
        "delete_c": RESOLUTION_CANDIDATES_DELETE_REJECTED,
        "replace_c": RESOLUTION_CANDIDATES_REPLACE_REJECTED,
    }[message]
    stored = resolutions.add_attempt(_attempt(offer), CANDIDATES)

    with pytest.raises(ResolutionsAppendOnlyViolation) as raised, migrated.begin() as connection:
        connection.execute(text(statement))

    assert str(raised.value) == expected
    assert resolutions.latest_for_offer(offer.id) == stored


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        (
            "INSERT INTO resolution_attempts SELECT 'y', offer_id, 'k', input_hash, employer, "
            "'fetched', cause, postings_seen, created_at FROM resolution_attempts",
            "ck_resolution_attempts_status",
        ),
        (
            "INSERT INTO resolution_candidates SELECT 'y', attempt_id, 4, title, location, url, "
            "similarity FROM resolution_candidates WHERE rank = 1",
            "ck_resolution_candidates_rank",
        ),
        (
            "INSERT INTO resolution_candidates SELECT 'y', attempt_id, 3, title, location, url, "
            "1001 FROM resolution_candidates WHERE rank = 1",
            "ck_resolution_candidates_similarity",
        ),
        (
            "INSERT INTO resolution_candidates SELECT 'y', attempt_id, 2, title, location, url, "
            "similarity FROM resolution_candidates WHERE rank = 1",
            "UNIQUE",
        ),
    ],
)
def test_the_schema_holds_its_constraints(
    resolutions: StoreResolutions,
    offer: Offer,
    migrated: Engine,
    statement: str,
    constraint: str,
) -> None:
    resolutions.add_attempt(_attempt(offer), CANDIDATES)

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(text(statement))


@pytest.mark.parametrize("call", ["add", "exists", "latest"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = StoreResolutions(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add_attempt(_attempt(offer), CANDIDATES)
        elif call == "exists":
            fresh.exists("0" * 16)
        else:
            fresh.latest_for_offer(offer.id)


def test_an_unreadable_row_is_a_store_error(
    resolutions: StoreResolutions, offer: Offer, migrated: Engine
) -> None:
    resolutions.add_attempt(_attempt(offer), CANDIDATES)
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER resolution_attempts_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE resolution_attempts SET status = 'fetched'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        resolutions.latest_for_offer(offer.id)


def test_the_0023_downgrade_refuses_while_an_attempt_is_stored(
    resolutions: StoreResolutions, offer: Offer, migrated: Engine
) -> None:
    resolutions.add_attempt(_attempt(offer), ())

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0022")

    assert "resolution_attempts" in inspect(migrated).get_table_names()


def test_the_0023_downgrade_drops_the_empty_tables_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0022")

    tables = set(inspect(migrated).get_table_names())
    assert not tables & {"resolution_attempts", "resolution_candidates"}
    assert run_migrations(migrated) == ("0022", "0035")
    assert {"resolution_attempts", "resolution_candidates"} <= set(
        inspect(migrated).get_table_names()
    )
