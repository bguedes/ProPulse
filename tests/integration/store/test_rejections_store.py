"""The adaptation rejections store (story 3.4): append-only, latest by cache key, encrypted."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update

from propulse.adapters.store import (
    RejectionRow,
    StoreOffers,
    StoreRejections,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.adaptation import NewRejection
from propulse.domain.claim_diff import Finding
from propulse.domain.claims import ClaimKind, derive_claims
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.ports.errors import AdaptationsAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.persona import faithful_document

CLOCK = datetime(2026, 9, 29, 8, 0, tzinfo=UTC)
INVENTED = "PROPULSE-INVENTED-AT-REST: led a team of twelve."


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
def rejections(sessions: StoreSessions) -> StoreRejections:
    return StoreRejections(sessions, clock=Ticking())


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


def new_rejection(offer: Offer, key: str | None = None, cache: str | None = None) -> NewRejection:
    run = key or short_hash(str(uuid7()))
    return NewRejection(
        run_key=run,
        cache_key=cache or run,
        offer_id=offer.id,
        cv_document=adapted_document(),
        findings=(Finding(kind=ClaimKind.BULLET, text=INVENTED, reason="no_source"),),
        drops=derive_claims(faithful_document()).claims[-1:],
        target_language="en",
        cv_version=1,
        prompt_version="p" * 16,
    )


def test_rows_append_and_the_latest_under_a_cache_key_is_read_back(
    rejections: StoreRejections, stored_offer: Offer
) -> None:
    assert rejections.latest_cached("a" * 16) is None
    first = rejections.add(new_rejection(stored_offer, "a" * 16))
    second = rejections.add(new_rejection(stored_offer, "b" * 16, cache="a" * 16))

    assert first.cv_document == adapted_document()
    assert first.findings == new_rejection(stored_offer).findings
    assert [claim.kind for claim in first.drops] == [ClaimKind.LANGUAGE]
    assert first.created_at.endswith("Z")
    assert rejections.latest_cached("a" * 16) == second
    assert rejections.latest_cached("c" * 16) is None


def test_a_run_key_is_written_once(rejections: StoreRejections, stored_offer: Offer) -> None:
    rejections.add(new_rejection(stored_offer, "c" * 16))

    with pytest.raises(StoreError):
        rejections.add(new_rejection(stored_offer, "c" * 16))


def test_a_rejection_needs_a_stored_offer(rejections: StoreRejections, stored_offer: Offer) -> None:
    orphan = new_rejection(stored_offer).model_copy(update={"offer_id": uuid7()})

    with pytest.raises(StoreError):
        rejections.add(orphan)


@pytest.mark.parametrize(
    "statement",
    [
        update(RejectionRow).values(target_language="fr"),
        delete(RejectionRow),
        text("INSERT OR REPLACE INTO adaptation_rejections SELECT * FROM adaptation_rejections"),
    ],
)
def test_the_table_is_append_only(
    rejections: StoreRejections, stored_offer: Offer, migrated: Engine, statement: object
) -> None:
    rejections.add(new_rejection(stored_offer))

    with pytest.raises(AdaptationsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(statement)  # type: ignore[call-overload]


def test_the_ungated_cv_and_its_findings_are_encrypted_at_rest(
    rejections: StoreRejections, stored_offer: Offer, db_path: Path
) -> None:
    rejections.add(new_rejection(stored_offer))

    for path in db_path.parent.glob("propulse.db*"):
        content = path.read_bytes()
        assert ADAPTED_MARKER.encode() not in content
        assert INVENTED.encode() not in content


def test_the_0016_downgrade_refuses_while_the_table_holds_a_row(
    rejections: StoreRejections, stored_offer: Offer, migrated: Engine
) -> None:
    rejections.add(new_rejection(stored_offer))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0015")

    assert "adaptation_rejections" in inspect(migrated).get_table_names()


def test_the_0016_downgrade_drops_an_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0015")

    assert "adaptation_rejections" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0015", "0025")


@pytest.mark.parametrize("call", ["add", "cached"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], stored_offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = make_engine(tmp_path / "fresh.db")  # never migrated: no tables
    store = StoreRejections(StoreSessions(fresh))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            store.add(new_rejection(stored_offer))
        else:
            store.latest_cached("a" * 16)


def test_an_unreadable_row_is_a_store_error(
    rejections: StoreRejections, stored_offer: Offer, migrated: Engine
) -> None:
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptation_rejections VALUES ('y', :offer, 'dddddddddddddddd', "
                "'dddddddddddddddd', '{}', 'not json', '[]', 'en', 1, 'p', 't', NULL)"
            ),
            {"offer": str(stored_offer.id)},
        )

    with pytest.raises(StoreError, match="could not be read back"):
        rejections.latest_cached("d" * 16)
