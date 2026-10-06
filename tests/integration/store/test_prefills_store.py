"""Story 6.5: the pre-fill outcomes, append-only, latest per Application (0035), and the stored
controls of one read (``form_of``)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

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
from propulse.domain.prefill_press import DraftingRecord
from propulse.domain.sent_question import SentEvent, SentRecord
from propulse.ports.errors import PrefillsAppendOnlyViolation
from tests.integration.store.test_packages_store import _offer

APPLY = "https://jobs.lever.co/acme/5a1b/apply"
FIRST_AT = "2026-10-05T03:00:00.000Z"
SECOND_AT = "2026-10-05T04:00:00.000Z"
AT = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)
AT_Z = "2026-10-05T05:00:00.000Z"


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
    assert run_migrations(migrated) == ("0034", "0038")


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


def test_the_derived_fields_are_never_stored_and_an_older_outcome_loads(
    migrated: Engine, sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    """Story 6.6: ``banner`` and ``empty_count`` are recomputed on every read; an outcome stored
    before ``not_attempted`` and ``remedy_code`` existed loads with neither."""
    offer, application = stored
    store = StorePrefills(sessions)
    store.add(_outcome(application, 1, DriverStatus.DEADLINE), offer_id=offer.id)
    with migrated.connect() as connection:
        raw = connection.execute(text("SELECT outcome FROM prefills")).scalar_one()
    assert "banner" not in raw and "empty_count" not in raw

    legacy = json.loads(raw)
    del legacy["not_attempted"], legacy["remedy_code"]
    legacy["package_version"] = 2
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO prefills (id, application_id, offer_id, package_version, status, "
                "outcome, created_at) VALUES ('ffffffff-ffff-7fff-bfff-ffffffffffff', :a, :o, 2, "
                "'deadline', :j, :at)"
            ),
            {"a": str(application.id), "o": str(offer.id), "j": json.dumps(legacy), "at": AT_Z},
        )

    latest = store.latest(application.id)
    assert latest is not None and latest.package_version == 2
    assert latest.not_attempted == () and latest.remedy_code is None
    assert latest.banner is not None and latest.banner.retry is True
    assert latest.empty_count == 1


def test_an_acknowledgement_is_a_marker_row_that_latest_skips(
    sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    """Story 6.6: the user's site check after ``page_acted`` is appended, never an outcome."""
    offer, application = stored
    store = StorePrefills(sessions)
    acted = _outcome(application, 1, DriverStatus.PAGE_ACTED)
    store.add(acted, offer_id=offer.id)
    assert store.acknowledged(application.id) is False

    store.acknowledge(application.id, offer_id=offer.id, package_version=1, at=SECOND_AT)

    assert store.acknowledged(application.id) is True
    assert store.latest(application.id) == acted
    store.add(_outcome(application, 1, DriverStatus.OK), offer_id=offer.id)
    assert store.acknowledged(application.id) is False


def test_a_drafting_record_is_kept_apart_from_outcomes_and_acknowledgements(
    sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    """Story 9.5: a press's drafting stop is appended; it hides no outcome and no site check."""
    offer, application = stored
    store = StorePrefills(sessions)
    assert store.latest_drafting(application.id) is None
    acted = _outcome(application, 1, DriverStatus.PAGE_ACTED)
    store.add(acted, offer_id=offer.id)
    store.acknowledge(application.id, offer_id=offer.id, package_version=1, at=SECOND_AT)
    record = DraftingRecord(job_id=UUID(int=7), observed_at=FIRST_AT, at=AT_Z)

    store.record_drafting(application.id, offer_id=offer.id, record=record)

    assert store.latest_drafting(application.id) == record
    assert store.latest(application.id) == acted
    assert store.acknowledged(application.id) is True
    with sessions.unit_of_work() as uow:
        row = uow.session.execute(
            text("SELECT package_version, status FROM prefills WHERE status = 'drafting'")
        ).one()
    assert tuple(row) == (0, "drafting")


def test_question_records_are_kept_per_fill_apart_from_outcomes_and_acknowledgements(
    sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    """Story 9.6: what happened to ``Tu l'as envoyée ?`` is appended per fill reference."""
    offer, application = stored
    store = StorePrefills(sessions)
    acted = _outcome(application, 2, DriverStatus.PAGE_ACTED).model_copy(update={"fill_ref": "f1"})
    store.add(acted, offer_id=offer.id)
    shown = SentRecord(fill_ref="f1", event=SentEvent.SHOWN, at=SECOND_AT)
    dismissed = SentRecord(fill_ref="f1", event=SentEvent.NOT_YET, at=AT_Z)
    other = SentRecord(fill_ref="f0", event=SentEvent.SHOWN, at=FIRST_AT)

    for record in (other, shown, dismissed):
        store.record_sent(application.id, offer_id=offer.id, package_version=2, record=record)

    assert store.sent_records(application.id, "f1") == (shown, dismissed)
    assert store.sent_records(application.id, "none") == ()
    assert store.latest(application.id) == acted  # the records are no pre-fill
    assert store.acknowledged(application.id) is False  # and no site check
    store.acknowledge(application.id, offer_id=offer.id, package_version=2, at=AT_Z)
    store.record_sent(application.id, offer_id=offer.id, package_version=2, record=shown)
    assert store.acknowledged(application.id) is True  # a later record hides no site check
    with sessions.unit_of_work() as uow:
        statuses = uow.session.execute(
            text("SELECT status FROM prefills WHERE status LIKE 'sent_%' ORDER BY id")
        ).scalars()
        assert list(statuses) == ["sent_shown", "sent_shown", "sent_not_yet", "sent_shown"]


def test_the_latest_handed_over_outcome_survives_a_later_press_that_handed_nothing_over(
    sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    """Story 9.6: the question is about the latest fill that handed its window over."""
    offer, application = stored
    store = StorePrefills(sessions)
    assert store.latest_handed_over(application.id) is None
    old = _outcome(application, 1, DriverStatus.OK)  # stored before 9.6: no reference
    store.add(old, offer_id=offer.id)
    assert store.latest_handed_over(application.id) is None
    handed = _outcome(application, 2, DriverStatus.OK).model_copy(update={"fill_ref": "f2"})
    store.add(handed, offer_id=offer.id)
    for status in (DriverStatus.DRIVER_BUSY, DriverStatus.DEADLINE, DriverStatus.FAILED):
        store.add(_outcome(application, 2, status), offer_id=offer.id)
    store.record_sent(
        application.id,
        offer_id=offer.id,
        package_version=2,
        record=SentRecord(fill_ref="f2", event=SentEvent.SHOWN, at=AT_Z),
    )

    assert store.latest_handed_over(application.id) == handed
    latest = store.latest(application.id)
    assert latest is not None and latest.status is DriverStatus.FAILED
