"""Story 8.6b: the sitemaps an entry accepted from a pasted URL found, append-only (0032)."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text

from propulse import observability
from propulse.adapters.store import StoreEmployerRegistry, StoreSessions, run_migrations
from propulse.adapters.store.append_only import (
    ENTRY_SITEMAPS_DELETE_REJECTED,
    ENTRY_SITEMAPS_ENTRY_REJECTED,
    ENTRY_SITEMAPS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    MatchedPosting,
    NewDeclaration,
    Provenance,
)
from propulse.ports.errors import EmployerRegistryAppendOnlyViolation, StoreError
from tests.fixtures.cv.fakes import RecordingSink

AT = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)
HOST = "careers.totalenergies.com"
URL = f"https://{HOST}/en/jobs/solution-architect-123"
GENERIC = Employer(
    name="TotalEnergies", aliases=("TotalEnergies",), kind=AtsKind.GENERIC, host=HOST
)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


def _ticks() -> Callable[[], datetime]:
    moments: Iterator[datetime] = (AT + timedelta(minutes=n) for n in range(10_000))
    return lambda: next(moments)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def store(migrated: Engine) -> StoreEmployerRegistry:
    return StoreEmployerRegistry(StoreSessions(migrated), clock=_ticks())


def _accepted(store: StoreEmployerRegistry) -> Declaration:
    return store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.ACCEPTED,
            provenance=Provenance.URL,
            company="TotalEnergies",
            entry=GENERIC,
            evidence=(MatchedPosting(UUID(int=3), "Solution Architect", "Paris", URL, 1000),),
        )
    )


def test_an_accepted_url_entry_reads_back_with_its_host(store: StoreEmployerRegistry) -> None:
    accepted = _accepted(store)

    (stored,) = store.declarations()

    assert stored == accepted
    assert stored.provenance is Provenance.URL
    assert stored.entry == GENERIC
    assert stored.entry is not None and stored.entry.host == HOST


def test_the_latest_recorded_sitemaps_of_each_entry_are_read_back(
    store: StoreEmployerRegistry,
) -> None:
    accepted = _accepted(store)
    store.add_entry_sitemaps(accepted.id, HOST, ())
    store.add_entry_sitemaps(accepted.id, HOST, (f"https://{HOST}/sitemap.xml",))

    assert store.entry_sitemaps() == {accepted.id: (f"https://{HOST}/sitemap.xml",)}


def test_a_record_naming_no_accepted_entry_is_refused(store: StoreEmployerRegistry) -> None:
    with pytest.raises(StoreError):
        store.add_entry_sitemaps(UUID(int=99), HOST, ())

    assert store.entry_sitemaps() == {}


def test_the_records_are_append_only(store: StoreEmployerRegistry, migrated: Engine) -> None:
    store.add_entry_sitemaps(_accepted(store).id, HOST, ())

    for statement, message in (
        ("UPDATE employer_entry_sitemaps SET sitemaps = '[\"x\"]'", ENTRY_SITEMAPS_UPDATE_REJECTED),
        ("DELETE FROM employer_entry_sitemaps", ENTRY_SITEMAPS_DELETE_REJECTED),
    ):
        with (
            pytest.raises(EmployerRegistryAppendOnlyViolation, match=message),
            migrated.begin() as connection,
        ):
            connection.execute(text(statement))


def test_a_trigger_refuses_a_record_of_a_rejected_row(
    store: StoreEmployerRegistry, migrated: Engine
) -> None:
    rejected = store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.REJECTED,
            provenance=Provenance.URL,
            company="TotalEnergies",
            entry=GENERIC,
        )
    )

    with (
        pytest.raises(EmployerRegistryAppendOnlyViolation, match=ENTRY_SITEMAPS_ENTRY_REJECTED),
        migrated.begin() as connection,
    ):
        connection.execute(
            text(
                "INSERT INTO employer_entry_sitemaps (id, entry_id, host, sitemaps, found_at) "
                "VALUES ('x', :entry, :host, '[]', '2026-10-05T09:00:00.000Z')"
            ),
            {"entry": str(rejected.id), "host": HOST},
        )


def test_an_unreadable_record_is_skipped_and_emitted(
    store: StoreEmployerRegistry, migrated: Engine, sink: RecordingSink
) -> None:
    accepted = _accepted(store)
    store.add_entry_sitemaps(accepted.id, HOST, ())
    store.add_entry_sitemaps(accepted.id, HOST, (f"https://{HOST}/sitemap.xml",))
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER employer_entry_sitemaps_no_update"))
        connection.execute(
            text("UPDATE employer_entry_sitemaps SET sitemaps = 'not json' WHERE sitemaps <> '[]'")
        )

    declarations, recorded = store.registry_state()

    assert [d.id for d in declarations] == [accepted.id]
    assert recorded == {accepted.id: ()}  # the earlier, readable record
    assert sink.by_event("store.entry_sitemaps_unreadable")[0].status == "skipped"


def test_a_record_for_a_revoked_entry_or_another_host_is_refused(
    store: StoreEmployerRegistry,
) -> None:
    accepted = _accepted(store)

    with pytest.raises(StoreError):
        store.add_entry_sitemaps(accepted.id, "other.example.com", ())
    store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.REVOKED,
            provenance=Provenance.URL,
            company="TotalEnergies",
            entry=GENERIC,
            entry_id=accepted.id,
        )
    )
    with pytest.raises(StoreError):
        store.add_entry_sitemaps(accepted.id, HOST, ())
    assert store.entry_sitemaps() == {}


def test_the_0032_downgrade_refuses_while_a_record_is_stored(
    store: StoreEmployerRegistry, migrated: Engine
) -> None:
    store.add_entry_sitemaps(_accepted(store).id, HOST, ())

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0031")

    assert "employer_entry_sitemaps" in inspect(migrated).get_table_names()


def test_the_0032_downgrade_drops_the_empty_table_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0031")

    assert "employer_entry_sitemaps" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0031", "0036")
