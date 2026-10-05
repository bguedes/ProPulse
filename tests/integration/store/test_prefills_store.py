"""Story 6.5: the pre-fill outcomes, append-only, latest per Application (0035), and the stored
controls of one read (``form_of``)."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text

from propulse.adapters.store import (
    StoreApplications,
    StoreObservedForms,
    StoreOffers,
    StorePrefills,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    PREFILLS_DELETE_REJECTED,
    PREFILLS_REPLACE_REJECTED,
    PREFILLS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.applications import Application
from propulse.domain.driver import (
    ControlKind,
    DriverStatus,
    FilledControl,
    FilledKind,
    ObservedControl,
    ObservedForm,
)
from propulse.domain.form_keys import FormKey, form_key
from propulse.domain.observed_fields import observed_target
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.prefill import PlanSkip, PrefillOutcome, SkippedField
from propulse.ports.errors import PrefillsAppendOnlyViolation
from tests.integration.store.test_packages_store import _offer

APPLY = "https://jobs.lever.co/acme/5a1b/apply"
FIRST_AT = "2026-10-05T03:00:00.000Z"
SECOND_AT = "2026-10-05T04:00:00.000Z"
AT = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def stored(sessions: StoreSessions) -> tuple[Offer, Application]:
    offer = _offer(sessions)
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    return offer, application


def _outcome(application: Application, version: int, status: DriverStatus | None) -> PrefillOutcome:
    filled = (
        ()
        if status is None
        else (FilledControl(reference="input|id|email", label="Email", kind=FilledKind.TEXT),)
    )
    return PrefillOutcome(
        application_id=application.id,
        package_version=version,
        status=status,
        filled=filled,
        skipped=(SkippedField(label="Salary", reference="input|id|s", reason=PlanSkip.NO_VALUE),),
        handed_over=status is DriverStatus.OK,
        at=FIRST_AT,
    )


def test_the_latest_outcome_of_an_application_is_answered(
    sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    store = StorePrefills(sessions)
    assert store.latest(application.id) is None

    store.add(_outcome(application, 1, None), offer_id=offer.id)
    store.add(_outcome(application, 2, DriverStatus.OK), offer_id=offer.id)

    latest = store.latest(application.id)
    assert latest == _outcome(application, 2, DriverStatus.OK)


def test_the_row_carries_the_application_the_version_and_the_status(
    migrated: Engine, sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    StorePrefills(sessions).add(_outcome(application, 3, DriverStatus.OK), offer_id=offer.id)
    StorePrefills(sessions).add(_outcome(application, 3, None), offer_id=offer.id)

    with migrated.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT application_id, offer_id, package_version, status, created_at "
                "FROM prefills ORDER BY id"
            )
        ).all()
    assert [tuple(row) for row in rows] == [
        (str(application.id), str(offer.id), 3, "ok", FIRST_AT),
        (str(application.id), str(offer.id), 3, None, FIRST_AT),
    ]
    indexes = {
        index["name"]: index["column_names"] for index in inspect(migrated).get_indexes("prefills")
    }
    assert indexes["ix_prefills_application_id"] == ["application_id", "id"]


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE prefills SET status = 'failed'", PREFILLS_UPDATE_REJECTED),
        ("DELETE FROM prefills", PREFILLS_DELETE_REJECTED),
    ],
)
def test_a_row_can_be_neither_changed_nor_deleted(
    statement: str,
    message: str,
    migrated: Engine,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
) -> None:
    offer, application = stored
    StorePrefills(sessions).add(_outcome(application, 1, DriverStatus.OK), offer_id=offer.id)

    with pytest.raises(PrefillsAppendOnlyViolation, match=message), migrated.begin() as c:
        c.execute(text(statement))


def test_an_id_is_written_once(
    migrated: Engine, sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    StorePrefills(sessions).add(_outcome(application, 1, DriverStatus.OK), offer_id=offer.id)

    with (
        pytest.raises(PrefillsAppendOnlyViolation, match=PREFILLS_REPLACE_REJECTED),
        migrated.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO prefills SELECT id, application_id, offer_id, package_version, "
                "status, outcome, created_at FROM prefills"
            )
        )


def test_the_downgrade_refuses_while_a_row_is_held(
    sessions: StoreSessions, migrated: Engine, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    StorePrefills(sessions).add(_outcome(application, 1, None), offer_id=offer.id)

    with pytest.raises(RuntimeError, match="holds rows"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0034")


def test_the_downgrade_drops_an_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0034")
    assert "prefills" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0034", "0035")


def _key() -> FormKey:
    key = form_key(APPLY)
    assert key is not None
    return key


def _form(label: str) -> ObservedForm:
    control = ObservedControl(reference="textarea|id|q", label=label, kind=ControlKind.TEXTAREA)
    return ObservedForm(host="jobs.lever.co", status=DriverStatus.OK, controls=(control,))


def test_form_of_answers_the_controls_of_the_read_that_produced_a_list(
    sessions: StoreSessions,
) -> None:
    offer = (
        StoreOffers(sessions, clock=lambda: AT)
        .add(
            _raw(),
            hydration="snippet_only",
            description=None,
        )
        .offer
    )
    store = StoreObservedForms(sessions)
    key = _key()
    for at, label in ((FIRST_AT, "First question?"), (SECOND_AT, "Second question?")):
        form = _form(label)
        store.add(key, offer_id=offer.id, target=observed_target(form, key.ats, at), form=form)

    first = store.form_of(key, FIRST_AT)
    second = store.form_of(key, SECOND_AT)

    assert first is not None and [c.label for c in first.controls] == ["First question?"]
    assert second is not None and [c.label for c in second.controls] == ["Second question?"]
    assert store.form_of(key, "2026-10-05T05:00:00.000Z") is None
    other = FormKey(key.ats, key.employer, "another")
    assert store.form_of(other, FIRST_AT) is None


def _raw() -> RawOffer:
    return RawOffer(
        source=MANUAL_SOURCE,
        native_id="observed-1",
        title="Architect",
        company="Acme",
        listing_url=APPLY,
        snippet="Architect · Acme",
    )
