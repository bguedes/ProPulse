"""The adaptations store (stories 3.1, 3.5): append-only, the latest current, tone flags."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update

from propulse.adapters.store import (
    AdaptationRow,
    StoreAdaptations,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.adaptation import NewAdaptation
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.tone import ToneRule, ToneViolation
from propulse.ports.errors import AdaptationsAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document

CLOCK = datetime(2026, 9, 24, 8, 0, tzinfo=UTC)


class Ticking:
    """A clock that moves one second per reading."""

    def __init__(self) -> None:
        self.now = CLOCK

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=1)
        return self.now


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def adaptations(sessions: StoreSessions) -> StoreAdaptations:
    return StoreAdaptations(sessions, clock=Ticking())


@pytest.fixture
def stored_offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id="https://example.com/1",
        title="Architect",
        company="Corp",
        listing_url="https://example.com/1",
        snippet="text",
    )
    return (
        StoreOffers(sessions, clock=lambda: CLOCK)
        .add(raw, hydration="pasted", description="text")
        .offer
    )


def new_adaptation(offer: Offer, key: str | None = None, cache: str | None = None) -> NewAdaptation:
    run = key or short_hash(str(uuid7()))
    return NewAdaptation(
        run_key=run,
        cache_key=cache or run,
        offer_id=offer.id,
        cv_document=adapted_document(),
        target_language="fr",
        cv_version=1,
        prompt_version="p" * 16,
    )


def test_rows_append_and_the_latest_is_current(
    adaptations: StoreAdaptations, stored_offer: Offer
) -> None:
    assert adaptations.current(stored_offer.id) is None
    first = adaptations.add(new_adaptation(stored_offer, "a" * 16))
    second = adaptations.add(new_adaptation(stored_offer, "b" * 16, cache="a" * 16))

    assert first.cv_document == adapted_document()
    assert (first.target_language, first.cv_version) == ("fr", 1)
    assert first.created_at.endswith("Z")
    assert adaptations.current(stored_offer.id) == second
    assert adaptations.latest_cached("a" * 16) == second
    assert adaptations.latest_cached("c" * 16) is None
    assert adaptations.current(uuid7()) is None


def test_a_run_key_is_written_once(adaptations: StoreAdaptations, stored_offer: Offer) -> None:
    adaptations.add(new_adaptation(stored_offer, "c" * 16))

    with pytest.raises(StoreError):
        adaptations.add(new_adaptation(stored_offer, "c" * 16))


def test_an_adaptation_needs_a_stored_offer(
    adaptations: StoreAdaptations, stored_offer: Offer
) -> None:
    orphan = new_adaptation(stored_offer).model_copy(update={"offer_id": uuid7()})

    with pytest.raises(StoreError):
        adaptations.add(orphan)


@pytest.mark.parametrize(
    "statement",
    [
        update(AdaptationRow).values(target_language="en"),
        delete(AdaptationRow),
        text("INSERT OR REPLACE INTO adaptations SELECT * FROM adaptations"),
    ],
)
def test_the_table_is_append_only(
    adaptations: StoreAdaptations, stored_offer: Offer, migrated: Engine, statement: object
) -> None:
    adaptations.add(new_adaptation(stored_offer))

    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(statement)  # type: ignore[call-overload]


def test_the_adapted_cv_is_encrypted_at_rest(
    adaptations: StoreAdaptations, stored_offer: Offer, db_path: Path
) -> None:
    adaptations.add(new_adaptation(stored_offer))

    for path in db_path.parent.glob("propulse.db*"):
        assert ADAPTED_MARKER.encode() not in path.read_bytes()


def test_the_0009_downgrade_refuses_while_the_table_holds_a_row(
    adaptations: StoreAdaptations, stored_offer: Offer, migrated: Engine
) -> None:
    adaptations.add(new_adaptation(stored_offer))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0008")

    assert "adaptations" in inspect(migrated).get_table_names()


def test_the_0009_downgrade_drops_an_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0008")

    assert "adaptations" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0008", "0030")


@pytest.mark.parametrize("call", ["add", "current", "cached"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], stored_offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = make_engine(tmp_path / "fresh.db")  # never migrated: no tables
    store = StoreAdaptations(StoreSessions(fresh))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            store.add(new_adaptation(stored_offer))
        elif call == "current":
            store.current(uuid7())
        else:
            store.latest_cached("a" * 16)


def test_an_unreadable_row_is_a_store_error(
    adaptations: StoreAdaptations, stored_offer: Offer, migrated: Engine
) -> None:
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptations VALUES ('y', :offer, 'dddddddddddddddd', "
                "'dddddddddddddddd', 'not json', 'en', 1, 'p', 't', '[]', '[]', 'baseline', "
                "NULL, NULL, 0, 0)"
            ),
            {"offer": str(stored_offer.id)},
        )

    with pytest.raises(StoreError, match="could not be read back"):
        adaptations.current(stored_offer.id)


# ------------------------------------------------------------------------ tone flags (3.5, 0017)

FLAGS = (
    ToneViolation(rule=ToneRule.BANNED_PHRASE, phrase="passionate", detail="a banned phrase"),
    ToneViolation(rule=ToneRule.EM_DASH, phrase="Built X \N{EM DASH} cut Y", detail="a dash"),
)


def test_tone_flags_round_trip(adaptations: StoreAdaptations, stored_offer: Offer) -> None:
    flagged = new_adaptation(stored_offer).model_copy(update={"tone_violations": FLAGS})

    stored = adaptations.add(flagged)

    assert stored.tone_violations == FLAGS
    assert adaptations.current(stored_offer.id) == stored
    assert adaptations.add(new_adaptation(stored_offer)).tone_violations == ()


def test_a_flagged_row_is_still_append_only(
    adaptations: StoreAdaptations, stored_offer: Offer, migrated: Engine
) -> None:
    adaptations.add(new_adaptation(stored_offer).model_copy(update={"tone_violations": FLAGS}))

    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(update(AdaptationRow).values(tone_violations="[]"))
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(delete(AdaptationRow))


def test_a_row_stored_before_0017_reads_back_unflagged(
    stored_offer: Offer, migrated: Engine, sessions: StoreSessions
) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0016")
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptations VALUES ('old', :offer, 'eeeeeeeeeeeeeeee', "
                "'eeeeeeeeeeeeeeee', :cv, 'en', 1, 'p', '2026-09-28T00:00:00.000Z')"
            ),
            {"offer": str(stored_offer.id), "cv": adapted_document().model_dump_json()},
        )

    assert run_migrations(migrated) == ("0016", "0030")
    current = StoreAdaptations(sessions).current(stored_offer.id)
    assert current is not None and current.tone_violations == ()
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM adaptations"))  # the 0009 triggers survived


def test_the_0017_downgrade_refuses_while_a_row_holds_flags(
    adaptations: StoreAdaptations, stored_offer: Offer, migrated: Engine
) -> None:
    adaptations.add(new_adaptation(stored_offer).model_copy(update={"tone_violations": FLAGS}))

    with pytest.raises(RuntimeError, match="tone flags"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0016")

    columns = {column["name"] for column in inspect(migrated).get_columns("adaptations")}
    assert "tone_violations" in columns


def test_the_0017_downgrade_drops_the_column_while_no_row_is_flagged(
    adaptations: StoreAdaptations, stored_offer: Offer, migrated: Engine
) -> None:
    adaptations.add(new_adaptation(stored_offer))

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0016")

    columns = {column["name"] for column in inspect(migrated).get_columns("adaptations")}
    assert "tone_violations" not in columns
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM adaptations"))  # the triggers survived
    assert run_migrations(migrated) == ("0016", "0030")
