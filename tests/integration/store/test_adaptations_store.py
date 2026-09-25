"""The adaptations store (story 3.1): append-only, the latest row current, encrypted at rest."""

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
    assert run_migrations(migrated) == ("0008", "0013")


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
                "'dddddddddddddddd', 'not json', 'en', 1, 'p', 't')"
            ),
            {"offer": str(stored_offer.id)},
        )

    with pytest.raises(StoreError, match="could not be read back"):
        adaptations.current(stored_offer.id)


def test_latest_matching_follows_the_cv_version_and_the_language(
    adaptations: StoreAdaptations, stored_offer: Offer
) -> None:
    french_v1 = adaptations.add(new_adaptation(stored_offer))
    english = new_adaptation(stored_offer).model_copy(update={"target_language": "en"})
    english_v1 = adaptations.add(english)
    french_v2 = adaptations.add(new_adaptation(stored_offer).model_copy(update={"cv_version": 2}))

    def match(version: int, language: str) -> object:
        return adaptations.latest_matching(
            stored_offer.id,
            cv_version=version,
            target_language=language,  # type: ignore[arg-type]
        )

    assert match(1, "fr") == french_v1
    assert match(1, "en") == english_v1
    assert match(2, "fr") == french_v2
    assert match(2, "en") is None
    assert adaptations.current(stored_offer.id) == french_v2
