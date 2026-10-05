"""Keyword flags and language rejections at rest (story 3.6, migration 0018)."""

from collections.abc import Callable

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    AdaptationRow,
    RejectionRow,
    StoreAdaptations,
    StoreOffers,
    StoreRejections,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.adaptation import NewAdaptation, NewRejection
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.ports.errors import AdaptationsAppendOnlyViolation
from tests.fixtures.adaptation import adapted_document

MISSING = ("Spark", "Données & co")


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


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
    return StoreOffers(sessions).add(raw, hydration="pasted", description="text").offer


def new_adaptation(offer: Offer, **update: object) -> NewAdaptation:
    run = short_hash(str(uuid7()))
    return NewAdaptation(
        run_key=run,
        cache_key=run,
        offer_id=offer.id,
        cv_document=adapted_document(),
        target_language="en",
        cv_version=1,
        prompt_version="p" * 16,
    ).model_copy(update=update)


def new_rejection(offer: Offer, **update: object) -> NewRejection:
    run = short_hash(str(uuid7()))
    return NewRejection(
        run_key=run,
        cache_key=run,
        offer_id=offer.id,
        cv_document=adapted_document(),
        target_language="fr",
        cv_version=1,
        prompt_version="p" * 16,
    ).model_copy(update=update)


def _columns(engine: Engine, table: str) -> set[str]:
    return {column["name"] for column in inspect(engine).get_columns(table)}


# ------------------------------------------------------------------------------------ round trips


def test_missing_keywords_round_trip(sessions: StoreSessions, stored_offer: Offer) -> None:
    store = StoreAdaptations(sessions)

    stored = store.add(new_adaptation(stored_offer, missing_keywords=MISSING))

    assert stored.missing_keywords == MISSING and stored.flagged
    assert store.current(stored_offer.id) == stored
    clean = store.add(new_adaptation(stored_offer))
    assert clean.missing_keywords == () and not clean.flagged


def test_a_language_rejection_round_trips(sessions: StoreSessions, stored_offer: Offer) -> None:
    store = StoreRejections(sessions)
    rejection = new_rejection(stored_offer, detected_language="en")

    stored = store.add(rejection)

    assert stored.detected_language == "en"
    assert stored.findings == () and stored.drops == () and not stored.claims_failed
    assert store.latest_cached(rejection.cache_key) == stored


def test_a_claims_only_rejection_names_no_language(
    sessions: StoreSessions, stored_offer: Offer
) -> None:
    stored = StoreRejections(sessions).add(new_rejection(stored_offer))

    assert stored.detected_language is None


@pytest.mark.parametrize("value", ["de", "EN", ""])
def test_an_unknown_language_is_refused_on_write(
    stored_offer: Offer, migrated: Engine, value: str
) -> None:
    with pytest.raises(IntegrityError, match="CHECK"), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptation_rejections VALUES ('y', :offer, 'dddddddddddddddd', "
                "'dddddddddddddddd', :cv, '[]', '[]', 'fr', 1, 'p', 't', :language)"
            ),
            {
                "offer": str(stored_offer.id),
                "cv": adapted_document().model_dump_json(),
                "language": value,
            },
        )


# ---------------------------------------------------------------------------------- append-only


def test_flagged_and_language_rows_stay_append_only(
    sessions: StoreSessions, stored_offer: Offer, migrated: Engine
) -> None:
    StoreAdaptations(sessions).add(new_adaptation(stored_offer, missing_keywords=MISSING))
    StoreRejections(sessions).add(new_rejection(stored_offer, detected_language="en"))

    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(update(AdaptationRow).values(missing_keywords="[]"))
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(delete(AdaptationRow))
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(update(RejectionRow).values(detected_language=None))
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(delete(RejectionRow))


# ------------------------------------------------------------------------------------ migrations


def test_rows_stored_before_0018_read_back_unflagged(
    stored_offer: Offer, migrated: Engine, sessions: StoreSessions
) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0017")
    cv = adapted_document().model_dump_json()
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptations VALUES ('old', :offer, 'eeeeeeeeeeeeeeee', "
                "'eeeeeeeeeeeeeeee', :cv, 'en', 1, 'p', '2026-09-28T00:00:00.000Z', '[]')"
            ),
            {"offer": str(stored_offer.id), "cv": cv},
        )
        connection.execute(
            text(
                "INSERT INTO adaptation_rejections VALUES ('rej', :offer, 'ffffffffffffffff', "
                "'ffffffffffffffff', :cv, '[]', '[]', 'en', 1, 'p', '2026-09-28T00:00:00.000Z')"
            ),
            {"offer": str(stored_offer.id), "cv": cv},
        )

    assert run_migrations(migrated) == ("0017", "0034")
    current = StoreAdaptations(sessions).current(stored_offer.id)
    assert current is not None and current.missing_keywords == ()
    rejection = StoreRejections(sessions).latest_cached("f" * 16)
    assert rejection is not None and rejection.detected_language is None
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM adaptations"))  # the 0009 triggers survived
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM adaptation_rejections"))  # and those of 0016


@pytest.mark.parametrize("held", ["keywords", "language"])
def test_the_0018_downgrade_refuses_while_a_row_holds_a_value(
    sessions: StoreSessions, stored_offer: Offer, migrated: Engine, held: str
) -> None:
    if held == "keywords":
        StoreAdaptations(sessions).add(new_adaptation(stored_offer, missing_keywords=MISSING))
    else:
        StoreRejections(sessions).add(new_rejection(stored_offer, detected_language="en"))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0017")

    assert "missing_keywords" in _columns(migrated, "adaptations")
    assert "detected_language" in _columns(migrated, "adaptation_rejections")


def test_the_0018_downgrade_drops_both_columns_while_nothing_is_held(
    sessions: StoreSessions, stored_offer: Offer, migrated: Engine
) -> None:
    StoreAdaptations(sessions).add(new_adaptation(stored_offer))
    StoreRejections(sessions).add(new_rejection(stored_offer))

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0017")

    assert "missing_keywords" not in _columns(migrated, "adaptations")
    assert "detected_language" not in _columns(migrated, "adaptation_rejections")
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM adaptations"))  # the triggers survived
    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM adaptation_rejections"))
    assert run_migrations(migrated) == ("0017", "0034")
