"""The Applications' transitions store (story 3.11): one unit of work, append-only rows."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    ApplicationTransitionRow,
    StoreApplications,
    StoreApplicationTransitions,
    StorePackageSnapshots,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.applications import to_application
from propulse.adapters.store.migrate import migration_config
from propulse.domain.applications import (
    Application,
    ApplicationAction,
    ApplicationStatus,
    IllegalTransition,
)
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.ports.errors import (
    ApplicationTransitionsAppendOnlyViolation,
    NotFrozen,
    PackageChanged,
    StoreError,
    StoreUnavailable,
)
from tests.integration.store.test_packages_store import Ticking, _offer, _snapshot

MARK = ApplicationAction.MARK_SUBMITTED
AT = datetime(2026, 9, 30, 10, 0, tzinfo=UTC)
COPY_ROW = (
    "INSERT INTO application_transitions SELECT 'y', application_id, {action}, from_status, "
    "to_status, {version}, at FROM application_transitions"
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
def transitions(sessions: StoreSessions) -> StoreApplicationTransitions:
    return StoreApplicationTransitions(sessions, clock=lambda: AT)


@pytest.fixture
def stored(sessions: StoreSessions) -> tuple[Offer, Application]:
    offer = _offer(sessions)
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    return offer, application


def _freeze(sessions: StoreSessions, stored: tuple[Offer, Application], *versions: int) -> None:
    offer, application = stored
    snapshots = StorePackageSnapshots(sessions, clock=Ticking())
    for version in versions:
        snapshots.add(_snapshot(offer, application, version))


def _status(sessions: StoreSessions, offer: Offer) -> ApplicationStatus:
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    return application.status


def _rows(migrated: Engine) -> int:
    with migrated.connect() as connection:
        return int(
            connection.execute(text("SELECT count(*) FROM application_transitions")).scalar_one()
        )


def test_a_mark_moves_the_status_and_records_the_latest_version(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
) -> None:
    offer, application = stored
    _freeze(sessions, stored, 1, 2)
    assert transitions.submitted(application.id) is None

    marked = transitions.mark(application.id, MARK, 2)

    assert marked.application_id == application.id
    assert marked.action is MARK
    assert marked.from_status is ApplicationStatus.IDENTIFIED
    assert marked.to_status is ApplicationStatus.SUBMITTED_MANUALLY
    assert marked.package_version == 2
    assert marked.at == "2026-09-30T10:00:00.000Z"
    assert _status(sessions, offer) is ApplicationStatus.SUBMITTED_MANUALLY
    assert transitions.submitted(application.id) == marked


def test_a_mark_before_any_copy_is_not_frozen_and_writes_nothing(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    offer, application = stored

    with pytest.raises(NotFrozen, match="run Copy Package"):
        transitions.mark(application.id, MARK, 1)

    assert _status(sessions, offer) is ApplicationStatus.IDENTIFIED
    assert _rows(migrated) == 0


def test_a_second_mark_is_illegal_names_the_status_and_writes_nothing(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    offer, application = stored
    _freeze(sessions, stored, 1)
    first = transitions.mark(application.id, MARK, 1)

    with pytest.raises(IllegalTransition, match="it is already marked as submitted") as raised:
        transitions.mark(application.id, MARK, 1)

    assert raised.value.current is ApplicationStatus.SUBMITTED_MANUALLY
    assert _rows(migrated) == 1
    assert transitions.submitted(application.id) == first


def test_a_package_ready_application_may_be_marked(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    offer, application = stored
    _freeze(sessions, stored, 1)
    with migrated.begin() as connection:
        connection.execute(text("UPDATE applications SET status = 'package_ready'"))

    marked = transitions.mark(application.id, MARK, 1)

    assert marked.from_status is ApplicationStatus.PACKAGE_READY
    assert _status(sessions, offer) is ApplicationStatus.SUBMITTED_MANUALLY


def test_two_marks_at_once_write_one_row(
    migrated: Engine,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def mark() -> None:
        # Each thread has its own sessions on the same database, like two requests.
        store = StoreApplicationTransitions(StoreSessions(migrated), clock=lambda: AT)
        barrier.wait()
        try:
            store.mark(application.id, MARK, 1)
            outcomes.append("marked")
        except IllegalTransition:
            outcomes.append("illegal")

    threads = [threading.Thread(target=mark) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(outcomes) == ["illegal", "marked"]
    assert _rows(migrated) == 1


def test_an_unknown_application_is_a_store_error(
    transitions: StoreApplicationTransitions, migrated: Engine
) -> None:
    with pytest.raises(StoreError, match="no such Application"):
        transitions.mark(uuid7(), MARK, 1)

    assert _rows(migrated) == 0


@pytest.mark.parametrize(
    "statement",
    [
        update(ApplicationTransitionRow).values(package_version=9),
        delete(ApplicationTransitionRow),
        text(
            "INSERT OR REPLACE INTO application_transitions SELECT * FROM application_transitions"
        ),
    ],
)
def test_the_transitions_are_append_only(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
    statement: object,
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    transitions.mark(application.id, MARK, 1)

    with (
        pytest.raises(ApplicationTransitionsAppendOnlyViolation),
        migrated.begin() as connection,
    ):
        connection.execute(statement)  # type: ignore[call-overload]


@pytest.mark.parametrize(
    ("action", "version", "constraint"),
    [
        ("'mark_submitted'", "NULL", "ck_application_transitions_submitted_version"),
        ("'mark_submitted'", "0", "ck_application_transitions_version"),
        ("'set_status'", "1", "ck_application_transitions_action"),
    ],
)
def test_the_database_refuses_a_row_the_domain_would_not_write(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
    action: str,
    version: str,
    constraint: str,
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    transitions.mark(application.id, MARK, 1)
    statement = text(COPY_ROW.format(action=action, version=version))

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(statement)


@pytest.mark.parametrize("call", ["mark", "submitted"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine],
    stored: tuple[Offer, Application],
    tmp_path: Path,
    call: str,
) -> None:
    _, application = stored
    fresh = StoreApplicationTransitions(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "mark":
            fresh.mark(application.id, MARK, 1)
        else:
            fresh.submitted(application.id)


def test_an_unreadable_row_is_a_store_error(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    transitions.mark(application.id, MARK, 1)
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER application_transitions_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE application_transitions SET from_status = 'sent'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        transitions.submitted(application.id)


def test_the_0022_downgrade_refuses_while_a_transition_is_stored(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    transitions.mark(application.id, MARK, 1)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0021")

    assert "application_transitions" in inspect(migrated).get_table_names()


def test_the_0022_downgrade_drops_the_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0021")

    assert "application_transitions" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0021", "0028")


def test_a_lost_compare_and_set_is_illegal_and_writes_nothing(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offer, application = stored
    _freeze(sessions, stored, 1)
    with migrated.begin() as connection:  # the row moved after the status was read
        connection.execute(text("UPDATE applications SET status = 'silent'"))
    stale = application.model_copy(update={"status": ApplicationStatus.IDENTIFIED})
    reads = iter([stale])

    def read(row: object) -> Application:
        return next(reads, None) or to_application(row)  # type: ignore[arg-type]

    monkeypatch.setattr("propulse.adapters.store.transitions.to_application", read)

    with pytest.raises(IllegalTransition, match="it is silent"):
        transitions.mark(application.id, MARK, 1)

    assert _status(sessions, offer) is ApplicationStatus.SILENT
    assert _rows(migrated) == 0


def test_a_non_markable_status_without_a_snapshot_is_illegal_not_unfrozen(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    offer, application = stored
    with migrated.begin() as connection:
        connection.execute(text("UPDATE applications SET status = 'offer_received'"))

    with pytest.raises(IllegalTransition, match="it is offer received"):
        transitions.mark(application.id, MARK, 1)

    assert _status(sessions, offer) is ApplicationStatus.OFFER_RECEIVED
    assert _rows(migrated) == 0


def test_the_database_holds_one_submission_per_application(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    transitions.mark(application.id, MARK, 1)
    statement = text(COPY_ROW.format(action="action", version="package_version"))

    with (
        pytest.raises(IntegrityError, match="UNIQUE"),
        migrated.begin() as connection,
    ):
        connection.execute(statement)

    assert _rows(migrated) == 1


@pytest.mark.parametrize("sent", [1, 3])
def test_a_mark_of_another_version_than_the_latest_is_refused_and_writes_nothing(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
    sent: int,
) -> None:
    offer, application = stored
    _freeze(sessions, stored, 1, 2)

    with pytest.raises(PackageChanged) as raised:
        transitions.mark(application.id, MARK, sent)

    assert (raised.value.sent, raised.value.latest) == (sent, 2)
    assert f"v2, not v{sent}" in str(raised.value)
    assert "copy the package again, paste it, then mark" in str(raised.value)
    assert _status(sessions, offer) is ApplicationStatus.IDENTIFIED
    assert _rows(migrated) == 0


def test_a_marked_application_is_illegal_before_its_version_is_compared(
    transitions: StoreApplicationTransitions,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    _, application = stored
    _freeze(sessions, stored, 1)
    transitions.mark(application.id, MARK, 1)
    _freeze(sessions, stored, 2)

    with pytest.raises(IllegalTransition):
        transitions.mark(application.id, MARK, 1)

    assert _rows(migrated) == 1
