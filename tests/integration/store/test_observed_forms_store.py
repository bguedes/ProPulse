"""Story 6.4: the observed field lists, keyed by ATS, employer and form, append-only (0034)."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text

from propulse.adapters.store import StoreObservedForms, StoreOffers, StoreSessions, run_migrations
from propulse.adapters.store.append_only import (
    OBSERVED_FORMS_DELETE_REJECTED,
    OBSERVED_FORMS_REPLACE_REJECTED,
    OBSERVED_FORMS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.ats import AtsType
from propulse.domain.driver import ControlKind, DriverStatus, ObservedControl, ObservedForm
from propulse.domain.form_keys import FormKey, form_key
from propulse.domain.observed_fields import observed_target
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.ports.errors import ObservedFormsAppendOnlyViolation

AT = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)
OBSERVED_AT = "2026-10-05T03:00:00.000Z"
APPLY = "https://jobs.lever.co/acme/5a1b/apply"


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id="1",
        title="Architect",
        company="Acme",
        location="Paris",
        listing_url=APPLY,
        snippet="Architect · Acme",
    )
    return (
        StoreOffers(sessions, clock=lambda: AT)
        .add(raw, hydration="snippet_only", description=None)
        .offer
    )


def _form(*labels: str) -> ObservedForm:
    controls = tuple(
        ObservedControl(reference=f"input|id|q{index}", label=label, kind=ControlKind.TEXTAREA)
        for index, label in enumerate(labels)
    )
    return ObservedForm(host="jobs.lever.co", status=DriverStatus.OK, controls=controls)


def _key() -> FormKey:
    key = form_key(APPLY)
    assert key is not None
    return key


def test_the_latest_list_of_a_key_is_answered(sessions: StoreSessions, offer: Offer) -> None:
    store = StoreObservedForms(sessions)
    key = _key()
    assert store.latest(key) is None

    for labels in (("First question",), ("Second question", "Third question")):
        form = _form(*labels)
        store.add(
            key,
            offer_id=offer.id,
            target=observed_target(form, key.ats, OBSERVED_AT),
            form=form,
        )

    latest = store.latest(key)
    assert latest is not None
    assert [field.label for field in latest.fields] == ["Second question", "Third question"]
    assert latest.observed_host == "jobs.lever.co"
    other = FormKey(AtsType.LEVER, "acme", "another-posting")
    assert store.latest(other) is None
    assert store.latest(FormKey(AtsType.ASHBY, key.employer, key.form)) is None


def test_the_row_carries_the_ats_the_employer_and_the_controls(
    migrated: Engine, sessions: StoreSessions, offer: Offer
) -> None:
    key = _key()
    form = _form("Why us?")
    StoreObservedForms(sessions).add(
        key, offer_id=offer.id, target=observed_target(form, key.ats, OBSERVED_AT), form=form
    )

    with migrated.connect() as connection:
        row = connection.execute(
            text(
                "SELECT ats, employer, form, host, observed_at, offer_id, controls, "
                "controls_truncated FROM observed_forms"
            )
        ).one()
    assert row[:6] == ("lever", "acme", "5a1b", "jobs.lever.co", OBSERVED_AT, str(offer.id))
    assert ObservedForm.model_validate_json(row[6]) == form
    assert not row[7]
    indexes = {
        index["name"]: index["column_names"]
        for index in inspect(migrated).get_indexes("observed_forms")
    }
    assert indexes["ix_observed_forms_key_id"] == ["ats", "employer", "form", "id"]


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE observed_forms SET employer = 'other'", OBSERVED_FORMS_UPDATE_REJECTED),
        ("DELETE FROM observed_forms", OBSERVED_FORMS_DELETE_REJECTED),
    ],
)
def test_a_row_can_be_neither_changed_nor_deleted(
    statement: str, message: str, migrated: Engine, sessions: StoreSessions, offer: Offer
) -> None:
    key = _key()
    form = _form("Why us?")
    StoreObservedForms(sessions).add(
        key, offer_id=offer.id, target=observed_target(form, key.ats, OBSERVED_AT), form=form
    )

    with pytest.raises(ObservedFormsAppendOnlyViolation, match=message), migrated.begin() as c:
        c.execute(text(statement))


def test_an_id_is_written_once(migrated: Engine, sessions: StoreSessions, offer: Offer) -> None:
    key = _key()
    form = _form("Why us?")
    StoreObservedForms(sessions).add(
        key, offer_id=offer.id, target=observed_target(form, key.ats, OBSERVED_AT), form=form
    )
    with migrated.connect() as connection:
        first = connection.execute(text("SELECT id FROM observed_forms")).scalar_one()

    with (
        pytest.raises(ObservedFormsAppendOnlyViolation, match=OBSERVED_FORMS_REPLACE_REJECTED),
        migrated.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO observed_forms (id, ats, employer, form, host, observed_at, "
                "offer_id, field_list, controls, controls_truncated) VALUES (:id, 'lever', "
                "'acme', 'x', 'h', 't', :offer, '{}', '{}', 0)"
            ),
            {"id": first, "offer": str(offer.id)},
        )


def test_the_downgrade_refuses_while_a_row_is_held(
    migrated: Engine, sessions: StoreSessions, offer: Offer
) -> None:
    key = _key()
    form = _form("Why us?")
    StoreObservedForms(sessions).add(
        key, offer_id=offer.id, target=observed_target(form, key.ats, OBSERVED_AT), form=form
    )

    with pytest.raises(RuntimeError, match="holds rows"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0033")


def test_the_downgrade_drops_an_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0033")
    assert "observed_forms" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0033", "0038")
