"""Hydration in the store (story 3.2): pasted text, the apply URL, and one Application per Offer."""

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import StoreOffers, StoreSessions, run_migrations
from propulse.adapters.store.applications import StoreApplications
from propulse.adapters.store.migrate import migration_config
from propulse.domain.applications import ApplicationStatus
from propulse.domain.ids import uuid7
from propulse.domain.offers import LINKEDIN_SOURCE, MANUAL_SOURCE, Offer, RawOffer
from propulse.ports.errors import StoreUnavailable

TEXT = "PROPULSE-HYDRATED-TEXT-7f21"
OTHER_TEXT = "PROPULSE-REHYDRATED-TEXT-0b3d"
APPLY_URL = "https://jobs.example.com/apply/42?utm_source=x"
TITLE, COMPANY, LOCATION = "Solution Architect", "Example Corp", "Paris"


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def offers(migrated: Engine) -> StoreOffers:
    return StoreOffers(
        StoreSessions(migrated), clock=lambda: datetime(2026, 9, 28, 8, 0, tzinfo=UTC)
    )


@pytest.fixture
def applications(migrated: Engine) -> StoreApplications:
    return StoreApplications(StoreSessions(migrated))


def _watcher_raw() -> RawOffer:
    return RawOffer(
        source=LINKEDIN_SOURCE,
        native_id="4012345678",
        title=TITLE,
        company=COMPANY,
        location=LOCATION,
        listing_url="https://www.linkedin.com/jobs/view/4012345678",
        snippet="We are hiring an architect.",
    )


def _manual_raw(url: str = "https://jobs.example.com/apply/42") -> RawOffer:
    return RawOffer(
        source=MANUAL_SOURCE,
        native_id=url,
        title=TITLE.upper(),  # the same fingerprint as the Watcher's
        company=COMPANY,
        location=LOCATION,
        listing_url=url,
        snippet="We are hiring.",
    )


def _snippet_offer(offers: StoreOffers) -> Offer:
    return offers.add(_watcher_raw(), hydration="snippet_only", description=None).offer


# ------------------------------------------------------------------------ hydrate


def test_hydrating_a_digest_offer_stores_its_text_and_creates_its_application(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    offer = _snippet_offer(offers)
    assert applications.for_offer(offer.id) is None

    done = offers.hydrate(offer.id, description=TEXT, apply_url=APPLY_URL, hydration="pasted")

    assert done is not None
    assert done.previous == "snippet_only"
    assert done.application_created
    assert done.offer.hydration == "pasted"
    assert done.offer.description == TEXT
    assert done.offer.apply_url == APPLY_URL  # as given, never canonicalised
    assert done.offer.snippet == offer.snippet  # the Watcher's snippet is untouched
    assert offers.get(offer.id) == done.offer
    application = applications.for_offer(offer.id)
    assert application is not None
    assert application.status is ApplicationStatus.IDENTIFIED
    assert application.created_at.endswith("Z")


def test_hydrating_without_an_apply_url_leaves_it_null(offers: StoreOffers) -> None:
    offer = _snippet_offer(offers)

    done = offers.hydrate(offer.id, description=TEXT, apply_url=None, hydration="pasted")

    assert done is not None and done.offer.apply_url is None


def test_rehydrating_replaces_the_text_and_keeps_the_application(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    offer = _snippet_offer(offers)
    offers.hydrate(offer.id, description=TEXT, apply_url=APPLY_URL, hydration="pasted")
    first = applications.for_offer(offer.id)

    again = offers.hydrate(offer.id, description=OTHER_TEXT, apply_url=None, hydration="pasted")

    assert again is not None
    assert again.previous == "pasted"
    assert not again.application_created
    assert again.offer.description == OTHER_TEXT
    assert again.offer.apply_url == APPLY_URL  # kept: none was given
    assert applications.for_offer(offer.id) == first
    replaced = offers.hydrate(
        offer.id, description=OTHER_TEXT, apply_url="https://b.example/2", hydration="pasted"
    )
    assert replaced is not None and replaced.offer.apply_url == "https://b.example/2"


def test_a_driven_offer_becomes_pasted(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    offer = offers.add(_watcher_raw(), hydration="driven", description=TEXT).offer
    first = applications.for_offer(offer.id)
    assert first is not None  # created with its text: already hydrated

    done = offers.hydrate(offer.id, description=OTHER_TEXT, apply_url=None, hydration="pasted")

    assert done is not None
    assert (done.previous, done.offer.hydration) == ("driven", "pasted")
    assert not done.application_created
    assert applications.for_offer(offer.id) == first


def test_a_clear_match_taken_back_leaves_the_snippet_and_the_application(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    # Story 9.3: Ce n'est pas elle on an auto-confirmed Offer.
    offer = _snippet_offer(offers)
    offers.hydrate(offer.id, description=TEXT, apply_url=APPLY_URL, hydration="driven")

    reverted = offers.revert_hydration(offer.id, description=TEXT)

    assert reverted is not None
    assert (reverted.hydration, reverted.description, reverted.apply_url) == (
        "snippet_only",
        None,
        None,
    )
    assert offers.get(offer.id) == reverted
    assert applications.for_offer(offer.id) is not None


@pytest.mark.parametrize(
    ("hydration", "held"), [("driven", OTHER_TEXT), ("pasted", TEXT)], ids=["other-text", "pasted"]
)
def test_a_text_changed_meanwhile_is_never_taken_back(
    offers: StoreOffers, hydration: str, held: str
) -> None:
    offer = _snippet_offer(offers)
    offers.hydrate(offer.id, description=held, apply_url=None, hydration=hydration)  # type: ignore[arg-type]

    assert offers.revert_hydration(offer.id, description=TEXT) is None
    stored = offers.get(offer.id)
    assert stored is not None
    assert (stored.hydration, stored.description) == (hydration, held)
    assert offers.revert_hydration(uuid7(), description=TEXT) is None


def test_hydrating_an_unknown_offer_writes_nothing(offers: StoreOffers) -> None:
    assert offers.hydrate(uuid7(), description=TEXT, apply_url=None, hydration="pasted") is None


def test_an_unusable_store_cannot_hydrate(make_engine: Callable[..., Engine]) -> None:
    sessions = StoreSessions(make_engine())  # never migrated: no offers table

    with pytest.raises(StoreUnavailable):
        StoreOffers(sessions).hydrate(uuid7(), description=TEXT, apply_url=None, hydration="pasted")
    with pytest.raises(StoreUnavailable):
        StoreApplications(sessions).for_offer(uuid7())


# ---------------------------------------------------------- an add over a digest Offer


def test_the_watcher_first_then_a_paste_hydrates_the_digest_offer(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    offer = _snippet_offer(offers)

    pasted = offers.add(_manual_raw(), hydration="pasted", description=TEXT, apply_url=APPLY_URL)

    assert not pasted.created
    assert pasted.hydrated
    assert pasted.application_created
    assert pasted.offer.id == offer.id
    assert pasted.offer.display_no == offer.display_no
    assert (pasted.offer.hydration, pasted.offer.description) == ("pasted", TEXT)
    assert pasted.offer.apply_url == APPLY_URL
    assert pasted.offer.source == LINKEDIN_SOURCE  # it stays the Watcher's Offer
    assert len(offers.list()) == 1
    assert applications.for_offer(offer.id) is not None


def test_an_add_over_a_hydrated_offer_is_a_duplicate_writing_nothing(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    offer = _snippet_offer(offers)
    offers.add(_manual_raw(), hydration="pasted", description=TEXT, apply_url=APPLY_URL)
    first = applications.for_offer(offer.id)

    again = offers.add(
        _manual_raw(), hydration="pasted", description=OTHER_TEXT, apply_url="https://b.example/"
    )

    assert not again.created and not again.hydrated and not again.application_created
    assert again.offer.description == TEXT
    assert again.offer.apply_url == APPLY_URL
    assert applications.for_offer(offer.id) == first


def test_a_watcher_add_never_hydrates(offers: StoreOffers) -> None:
    offer = _snippet_offer(offers)

    again = offers.add(_watcher_raw(), hydration="snippet_only", description=None)

    assert not again.created and not again.hydrated
    assert again.offer == offer


def test_a_new_pasted_offer_has_an_application_and_a_new_snippet_offer_none(
    offers: StoreOffers, applications: StoreApplications
) -> None:
    pasted = offers.add(_manual_raw(), hydration="pasted", description=TEXT)
    snippet = offers.add(
        _watcher_raw().model_copy(update={"title": "Data Architect", "native_id": "9"}),
        hydration="snippet_only",
        description=None,
    )

    assert pasted.created and pasted.application_created
    assert pasted.offer.apply_url is None  # a new Offer's URL is its listing URL
    assert snippet.created and not snippet.application_created
    assert applications.for_offer(pasted.offer.id) is not None
    assert applications.for_offer(snippet.offer.id) is None


# ------------------------------------------------------------------------ the schema


def test_an_offer_has_at_most_one_application(offers: StoreOffers, migrated: Engine) -> None:
    offer = offers.add(_manual_raw(), hydration="pasted", description=TEXT).offer

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("INSERT INTO applications (id, offer_id, status) VALUES (:id, :offer, :s)"),
            {"id": str(uuid7()), "offer": str(offer.id), "s": "identified"},
        )


def test_the_status_is_held_to_the_closed_enum(offers: StoreOffers, migrated: Engine) -> None:
    offer = _snippet_offer(offers)

    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text("INSERT INTO applications (id, offer_id, status) VALUES (:id, :offer, :s)"),
            {"id": str(uuid7()), "offer": str(offer.id), "s": "sent"},
        )


def test_the_statuses_allowed_are_the_enum(migrated: Engine) -> None:
    [check] = [
        constraint["sqltext"]
        for constraint in inspect(migrated).get_check_constraints("applications")
        if constraint["name"] == "ck_applications_status"
    ]

    assert all(f"'{status.value}'" in check for status in ApplicationStatus)


# ----------------------------------------------------------------- migration 0015


def _insert_offer(connection: Connection, number: int, hydration: str) -> UUID:
    offer_id = uuid7()
    connection.execute(
        text(
            "INSERT INTO offers (id, display_no, source, native_id, title, company, listing_url,"
            " snippet, fingerprint, hydration, description, first_seen_at) VALUES (:id, :no,"
            " 'manual', :native, 't', 'c', :native, 's', :fp, :h, :d, '2026-09-28T08:00:00.000Z')"
        ),
        {
            "id": str(offer_id),
            "no": number,
            "native": f"https://e.example/{number}",
            "fp": f"fp{number}",
            "h": hydration,
            "d": None if hydration == "snippet_only" else TEXT,
        },
    )
    return offer_id


def test_the_upgrade_backfills_one_application_per_hydrated_offer(
    migrated: Engine, applications: StoreApplications
) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0014")
        pasted = _insert_offer(connection, 1, "pasted")
        driven = _insert_offer(connection, 2, "driven")
        snippet = _insert_offer(connection, 3, "snippet_only")

    assert run_migrations(migrated) == ("0014", "0038")

    for offer_id in (pasted, driven):
        found = applications.for_offer(offer_id)
        assert found is not None and found.status is ApplicationStatus.IDENTIFIED
        assert found.id.version == 7
    assert applications.for_offer(snippet) is None


def test_the_0015_downgrade_refuses_while_an_application_exists(
    offers: StoreOffers, migrated: Engine
) -> None:
    offers.add(_manual_raw(), hydration="pasted", description=TEXT)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0014")

    assert "applications" in inspect(migrated).get_table_names()


def test_the_0015_downgrade_drops_the_table_and_the_column_when_empty(
    offers: StoreOffers, migrated: Engine
) -> None:
    _snippet_offer(offers)

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0014")

    assert "applications" not in inspect(migrated).get_table_names()
    columns = {column["name"] for column in inspect(migrated).get_columns("offers")}
    assert "apply_url" not in columns
    assert run_migrations(migrated) == ("0014", "0038")
