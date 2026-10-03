"""The package snapshots store (story 3.10A): append-only, one row per Application and version."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, inspect, text, update
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    PackageSnapshotRow,
    StoreApplications,
    StoreOffers,
    StorePackageSnapshots,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.applications import Application
from propulse.domain.ats import anticipate, with_values
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.packages import NewPackageSnapshot, PackageAnswer, PackageContent
from propulse.ports.errors import (
    PackageSnapshotsAppendOnlyViolation,
    PackageVersionTaken,
    StoreError,
    StoreUnavailable,
)
from tests.fixtures.adaptation import adapted_document

CLOCK = datetime(2026, 9, 30, 8, 0, tzinfo=UTC)
PATH = "C:\\Users\\bruno\\ProPulse\\offers\\x\\v{version}\\Alex Example - CV.docx"
BLOCK = "--- First name ---\nAlex\n--- CV file ---\nC:\\x.docx"
COPY_ROW = (
    "INSERT INTO package_snapshots SELECT 'y', application_id, offer_id, {version}, created_at, "
    "adaptation_run_key, answers_run_key, target_language, {cv_document}, answers, field_list, "
    "block, docx_host_path, docx_hash, pdf_host_path, pdf_hash FROM package_snapshots"
)
"""Copies the stored row under the id ``y``, with ``version`` and ``cv_document`` as given."""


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
def snapshots(sessions: StoreSessions) -> StorePackageSnapshots:
    return StorePackageSnapshots(sessions, clock=Ticking())


def _offer(sessions: StoreSessions, number: int = 1) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id=f"https://example.com/{number}",
        title=f"Architect {number}",
        company=f"Corp {number}",
        listing_url=f"https://example.com/{number}",
        snippet="text",
    )
    return (
        StoreOffers(sessions, clock=lambda: CLOCK)
        .add(raw, hydration="pasted", description="text")
        .offer
    )


@pytest.fixture
def stored(sessions: StoreSessions) -> tuple[Offer, Application]:
    offer = _offer(sessions)
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    return offer, application


def _snapshot(offer: Offer, application: Application, version: int = 1) -> NewPackageSnapshot:
    path = PATH.format(version=version)
    content = PackageContent(
        adaptation_run_key="a" * 16,
        answers_run_key=None if version == 1 else "b" * 16,
        target_language="fr",
        cv_document=adapted_document(),
        answers=(PackageAnswer(field="Why this role", text="Line one.\nLine two."),),
        field_list=with_values(anticipate(offer.listing_url), adapted_document().header, path),
    )
    return NewPackageSnapshot(
        **dict(content),
        application_id=application.id,
        offer_id=offer.id,
        package_version=version,
        block=BLOCK,
        docx_host_path=path,
        docx_hash="d" * 16,
        pdf_host_path=path.removesuffix(".docx") + ".pdf",
        pdf_hash="e" * 16,
    )


def test_a_snapshot_round_trips(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    assert snapshots.latest(application.id) is None

    added = snapshots.add(_snapshot(offer, application))

    assert added.created_at.endswith("Z")
    assert added.model_dump(exclude={"created_at"}) == _snapshot(offer, application).model_dump()
    assert snapshots.latest(application.id) == added
    assert snapshots.latest_for_offer(offer.id) == added
    assert snapshots.latest_for_offer(uuid7()) is None


def test_the_latest_is_the_highest_version(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application, 1))
    second = snapshots.add(_snapshot(offer, application, 2))

    assert snapshots.latest(application.id) == second
    assert snapshots.latest_for_offer(offer.id) == second


def test_a_version_is_written_once_per_application(
    snapshots: StorePackageSnapshots, sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application))
    called: list[bool] = []

    with pytest.raises(StoreError):
        snapshots.add(_snapshot(offer, application), before_commit=lambda: called.append(True))

    assert called == []  # the insert failed first: no file would be placed
    other_offer = _offer(sessions, 2)
    other = StoreApplications(sessions).for_offer(other_offer.id)
    assert other is not None
    assert snapshots.add(_snapshot(other_offer, other)).package_version == 1


def test_a_failure_before_commit_rolls_the_row_back(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored

    def refuse() -> None:
        raise OSError("the rename failed")

    with pytest.raises(OSError, match="rename"):
        snapshots.add(_snapshot(offer, application), before_commit=refuse)

    assert snapshots.latest(application.id) is None


def test_before_commit_runs_after_the_insert(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    called: list[bool] = []

    added = snapshots.add(_snapshot(offer, application), before_commit=lambda: called.append(True))

    assert called == [True]
    assert snapshots.latest(application.id) == added


@pytest.mark.parametrize(
    "statement",
    [
        update(PackageSnapshotRow).values(block="changed"),
        delete(PackageSnapshotRow),
        text("INSERT OR REPLACE INTO package_snapshots SELECT * FROM package_snapshots"),
    ],
)
def test_the_snapshots_are_append_only(
    snapshots: StorePackageSnapshots,
    stored: tuple[Offer, Application],
    migrated: Engine,
    statement: object,
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application))

    with pytest.raises(PackageSnapshotsAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(statement)  # type: ignore[call-overload]


def test_a_version_below_one_is_refused_by_the_database(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application], migrated: Engine
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application))

    statement = text(COPY_ROW.format(version="0", cv_document="cv_document"))

    with pytest.raises(IntegrityError, match="ck_package_snapshots_version"):  # noqa: SIM117
        with migrated.begin() as connection:
            connection.execute(statement)


@pytest.mark.parametrize("call", ["add", "latest", "latest_for_offer"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine],
    stored: tuple[Offer, Application],
    tmp_path: Path,
    call: str,
) -> None:
    offer, application = stored
    fresh = StorePackageSnapshots(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(_snapshot(offer, application))
        elif call == "latest":
            fresh.latest(application.id)
        else:
            fresh.latest_for_offer(offer.id)


def test_an_unreadable_row_is_a_store_error(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application], migrated: Engine
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application))
    with migrated.begin() as connection:
        connection.execute(text(COPY_ROW.format(version="2", cv_document="'not json'")))

    with pytest.raises(StoreError, match="could not be read back"):
        snapshots.latest(application.id)


def test_the_0021_downgrade_refuses_while_a_snapshot_is_stored(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application], migrated: Engine
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0020")

    assert "package_snapshots" in inspect(migrated).get_table_names()


def test_the_0021_downgrade_drops_the_empty_table(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0020")

    assert "package_snapshots" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0020", "0026")


def test_a_second_copy_of_a_version_is_told_it_was_taken(
    snapshots: StorePackageSnapshots, stored: tuple[Offer, Application]
) -> None:
    offer, application = stored
    snapshots.add(_snapshot(offer, application))

    with pytest.raises(PackageVersionTaken):
        snapshots.add(_snapshot(offer, application))


def test_a_snapshot_of_another_offer_than_its_application_s_is_refused(
    snapshots: StorePackageSnapshots, sessions: StoreSessions, stored: tuple[Offer, Application]
) -> None:
    _, application = stored
    other = _offer(sessions, 2)

    with pytest.raises(PackageSnapshotsAppendOnlyViolation, match="not the one of the application"):
        snapshots.add(_snapshot(other, application))

    assert snapshots.latest(application.id) is None


def test_the_latest_of_an_offer_is_its_own_application_s(
    snapshots: StorePackageSnapshots,
    sessions: StoreSessions,
    stored: tuple[Offer, Application],
    migrated: Engine,
) -> None:
    offer, application = stored
    own = snapshots.add(_snapshot(offer, application))
    other_offer = _offer(sessions, 2)
    other = StoreApplications(sessions).for_offer(other_offer.id)
    assert other is not None
    with migrated.begin() as connection:  # a row the trigger would refuse, forced in
        connection.execute(text("DROP TRIGGER package_snapshots_offer_of_application"))
    stray = _snapshot(offer, other, 5)
    snapshots.add(stray)

    assert snapshots.latest_for_offer(offer.id) == own
    assert snapshots.latest(other.id) is not None
