"""The Offer store: monotonic numbers, deduplication on both keys, and concurrent adds."""

import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, Select, insert, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import OfferRow, StoreOffers, StoreSessions, run_migrations
from propulse.adapters.store import offers as offers_module
from propulse.adapters.store.migrate import migration_config
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, OfferAddOutcome, RawOffer, fingerprint
from propulse.ports.errors import StoreError, StoreUnavailable

MARKER = "PROPULSE-OFFER-TEXT-3c9e"


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def offers(migrated: Engine) -> StoreOffers:
    return StoreOffers(
        StoreSessions(migrated), clock=lambda: datetime(2026, 9, 24, 8, 0, tzinfo=UTC)
    )


def _raw(native_id: str = "https://example.com/1", **changes: object) -> RawOffer:
    fields: dict[str, object] = {
        "source": MANUAL_SOURCE,
        "native_id": native_id,
        "title": "Solution Architect",
        "company": "Example Corp",
        "location": "Paris",
        "listing_url": native_id,
        "snippet": "We are hiring.",
    }
    return RawOffer.model_validate({**fields, **changes})


def _add(offers: StoreOffers, raw: RawOffer | None = None) -> OfferAddOutcome:
    return offers.add(raw or _raw(), hydration="pasted", description=MARKER)


def _add_snippet(offers: StoreOffers, raw: RawOffer | None = None) -> OfferAddOutcome:
    """An Offer as the Watcher stores it: a snippet, no text, hence no Application."""
    return offers.add(raw or _raw(), hydration="snippet_only", description=None)


def test_the_first_offer_is_1_and_round_trips(offers: StoreOffers) -> None:
    assert offers.list() == []

    outcome = _add(offers, _raw(posted_date=date(2026, 9, 20)))

    assert outcome.created
    offer = outcome.offer
    assert offer.display_no == 1
    assert offer.first_seen_at == "2026-09-24T08:00:00.000Z"
    assert offer.fingerprint == fingerprint("Example Corp", "Solution Architect", "Paris")
    assert offer.posted_date == date(2026, 9, 20)
    assert offer.description == MARKER
    assert offers.get(offer.id) == offer
    assert offers.get_by_display_no(1) == offer


def test_numbers_are_monotonic_and_the_list_is_newest_first(offers: StoreOffers) -> None:
    for index in range(3):
        _add(offers, _raw(f"https://example.com/{index}", title=f"Architect {index}"))

    assert [offer.display_no for offer in offers.list()] == [3, 2, 1]


def test_the_same_source_and_native_id_writes_nothing(offers: StoreOffers) -> None:
    first = _add(offers).offer

    again = _add(offers, _raw(title="A different title", company="Other"))

    assert not again.created
    assert again.offer == first
    assert len(offers.list()) == 1


def test_the_same_fingerprint_under_another_id_writes_nothing(offers: StoreOffers) -> None:
    first = _add(offers).offer

    again = _add(offers, _raw("https://other.example.org/9", title="SOLUTION architect!"))

    assert not again.created
    assert again.offer.id == first.id
    assert len(offers.list()) == 1


def test_a_native_id_match_wins_over_a_fingerprint_match(offers: StoreOffers) -> None:
    first = _add(offers, _raw("https://example.com/a")).offer
    second = _add(offers, _raw("https://example.com/b", title="Data Architect")).offer
    assert first.fingerprint != second.fingerprint

    again = _add(offers, _raw("https://example.com/b"))  # URL B, fingerprint of Offer #1

    assert not again.created
    assert again.offer == second
    assert again.offer.display_no == 2
    assert len(offers.list()) == 2


def test_the_native_id_is_scoped_by_source(offers: StoreOffers) -> None:
    _add(offers)

    other = _add(offers, _raw(source="linkedin", title="Data Architect"))

    assert other.created
    assert other.offer.display_no == 2


def test_unknown_offers_are_none(offers: StoreOffers) -> None:
    assert offers.get(uuid7()) is None
    assert offers.get_by_display_no(7) is None


def test_concurrent_identical_adds_store_one_row(offers: StoreOffers) -> None:
    results: list[OfferAddOutcome] = []
    start = threading.Barrier(8)

    def add() -> None:
        start.wait()
        results.append(_add(offers))

    threads = [threading.Thread(target=add) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(offers.list()) == 1
    assert sum(result.created for result in results) == 1
    assert {result.offer.display_no for result in results} == {1}


def test_concurrent_repositories_on_one_store_store_one_row(migrated: Engine) -> None:
    sessions = StoreSessions(migrated)
    repositories = [StoreOffers(sessions) for _ in range(4)]
    results: list[OfferAddOutcome] = []
    start = threading.Barrier(len(repositories))

    def add(repository: StoreOffers) -> None:
        start.wait()
        results.append(_add(repository))

    threads = [threading.Thread(target=add, args=(repo,)) for repo in repositories]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(results) == len(repositories)
    assert len(repositories[0].list()) == 1
    assert sum(result.created for result in results) == 1
    assert {result.offer.display_no for result in results} == {1}


def test_a_unique_violation_is_read_back_as_a_duplicate(
    offers: StoreOffers, migrated: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored = _add(offers).offer
    real = offers_module._duplicate
    calls: list[int] = []

    def blind_once(raw: RawOffer, key: str) -> Select[tuple[OfferRow]]:
        calls.append(1)
        statement = real(raw, key)
        return statement.where(OfferRow.id == "none") if len(calls) == 1 else statement

    monkeypatch.setattr(offers_module, "_duplicate", blind_once)

    again = _add(offers)

    assert not again.created
    assert again.offer == stored
    assert len(offers.list()) == 1


def test_the_display_number_is_unique_in_the_schema(migrated: Engine) -> None:
    indexes = {index["name"]: index for index in inspect(migrated).get_indexes("offers")}

    assert indexes["uq_offers_display_no"]["unique"]
    assert indexes["uq_offers_source_native_id"]["unique"]
    assert indexes["uq_offers_source_native_id"]["column_names"] == ["source", "native_id"]
    assert indexes["ix_offers_fingerprint"]["column_names"] == ["fingerprint"]


def test_a_corrupt_row_is_a_store_error_naming_no_content(
    offers: StoreOffers, migrated: Engine
) -> None:
    with migrated.begin() as connection:
        connection.execute(
            insert(OfferRow).values(
                id="not-a-uuid",
                display_no=1,
                source=MANUAL_SOURCE,
                native_id="x",
                title="t",
                company="c",
                listing_url="x",
                snippet=MARKER,
                fingerprint="f",
                hydration="pasted",
                first_seen_at="2026-09-24T08:00:00.000Z",
            )
        )

    with pytest.raises(StoreError) as raised:
        offers.list()

    assert MARKER not in str(raised.value)


def test_the_text_is_encrypted_at_rest(offers: StoreOffers, db_path: Path) -> None:
    _add(offers)

    for path in db_path.parent.glob("propulse.db*"):
        assert MARKER.encode() not in path.read_bytes()


def test_the_0006_downgrade_refuses_while_an_offer_exists(
    offers: StoreOffers, migrated: Engine
) -> None:
    _add_snippet(offers)  # no Application, so 0015 steps down and 0006 is the one refusing

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0005")

    assert "offers" in inspect(migrated).get_table_names()


def test_the_0006_downgrade_drops_an_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0005")

    assert "offers" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0005", "0037")


@pytest.mark.parametrize("call", ["list", "add", "get_by_display_no"])
def test_an_unusable_store_is_unavailable(make_engine: Callable[..., Engine], call: str) -> None:
    offers = StoreOffers(StoreSessions(make_engine()))  # never migrated: no offers table

    with pytest.raises(StoreUnavailable):
        if call == "list":
            offers.list()
        elif call == "add":
            _add(offers)
        else:
            offers.get_by_display_no(1)


# ------------------------------------------------------------------ the dream flag (2.6)


def test_a_new_offer_is_not_a_dream_and_the_flag_persists(offers: StoreOffers) -> None:
    offer = _add(offers).offer
    assert offer.is_dream is False

    set_on = offers.set_dream(offer.id, True)
    again = offers.set_dream(offer.id, True)

    assert set_on is not None and set_on[1] is True and set_on[0].is_dream is True
    assert again is not None and again[1] is False
    stored = offers.get(offer.id)
    assert stored is not None and stored.is_dream is True
    assert offers.list()[0].is_dream is True
    off = offers.set_dream(offer.id, False)
    assert off is not None and off[1] is True and off[0].is_dream is False


def test_setting_the_dream_of_an_unknown_offer_writes_nothing(offers: StoreOffers) -> None:
    assert offers.set_dream(uuid7(), True) is None


def test_the_dream_column_holds_only_0_or_1(offers: StoreOffers, migrated: Engine) -> None:
    offer = _add(offers).offer

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("UPDATE offers SET is_dream = 2 WHERE id = :id"), {"id": str(offer.id)}
        )


def test_the_0013_downgrade_refuses_while_an_offer_is_a_dream(
    offers: StoreOffers, migrated: Engine
) -> None:
    offer = _add_snippet(offers).offer  # no Application, so 0015 steps down
    offers.set_dream(offer.id, True)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0012")

    columns = {column["name"] for column in inspect(migrated).get_columns("offers")}
    assert "is_dream" in columns


def test_the_0013_downgrade_drops_the_column_when_no_offer_is_a_dream(
    offers: StoreOffers, migrated: Engine
) -> None:
    _add_snippet(offers)  # no Application, so 0015 steps down

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0012")

    columns = {column["name"] for column in inspect(migrated).get_columns("offers")}
    assert "is_dream" not in columns
    assert run_migrations(migrated) == ("0012", "0037")
    assert offers.list()[0].is_dream is False


def test_an_unusable_store_cannot_set_a_dream(make_engine: Callable[..., Engine]) -> None:
    offers = StoreOffers(StoreSessions(make_engine()))  # never migrated: no offers table

    with pytest.raises(StoreUnavailable):
        offers.set_dream(uuid7(), True)
