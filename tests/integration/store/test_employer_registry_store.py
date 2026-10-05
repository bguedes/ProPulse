"""The registry proposals' store (story 8.6a): append-only rows, their invariants, retention."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    StoreAuditSecret,
    StoreEmployerRegistry,
    StoreSessions,
    StoreSettings,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    EMPLOYER_DECLARATIONS_DELETE_REJECTED,
    EMPLOYER_DECLARATIONS_ENTRY_REJECTED,
    EMPLOYER_DECLARATIONS_REPLACE_REJECTED,
    EMPLOYER_DECLARATIONS_UPDATE_REJECTED,
    EMPLOYER_PROBES_DELETE_REJECTED,
    EMPLOYER_PROBES_REPLACE_REJECTED,
    EMPLOYER_PROBES_UPDATE_REJECTED,
    PROBE_BACKOFFS_DELETE_REJECTED,
    PROBE_RUNS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.registry_proposals import (
    DeclarationAction,
    HostBackoff,
    MatchedPosting,
    NewDeclaration,
    NewProbe,
    ProbeOutcome,
    Provenance,
    active_entries,
)
from propulse.ports.errors import EmployerRegistryAppendOnlyViolation, StoreError, StoreUnavailable

AT = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)
KEY = "b" * 16
MATCH = MatchedPosting(
    UUID(int=7), "Delivery Lead", "Brussels", "https://jobs.lever.co/adventureworks/1", 1000
)
ENTRY = Employer(
    name="Adventure Works", aliases=("Adventure Works",), kind=AtsKind.LEVER, board="adventureworks"
)
WORKDAY = Employer(
    name="Northwind",
    aliases=("Northwind", "Northwind FR"),
    kind=AtsKind.WORKDAY,
    host="northwind.wd103.myworkdayjobs.com",
    tenant="northwind",
    sites=("NorthwindCareers",),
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
def store(migrated: Engine) -> StoreEmployerRegistry:
    return StoreEmployerRegistry(StoreSessions(migrated), clock=_ticks())


def _probe(
    outcome: ProbeOutcome = ProbeOutcome.PROPOSED, matches: tuple[MatchedPosting, ...] = (MATCH,)
) -> NewProbe:
    return NewProbe(
        company="Adventure Works",
        company_key="adventure works",
        kind=AtsKind.LEVER,
        slug="adventureworks",
        outcome=outcome,
        cause=None if outcome is ProbeOutcome.PROPOSED else "http_404",
        matches=matches,
        run_key=KEY,
    )


def _accepted(store: StoreEmployerRegistry, probe_id: UUID) -> NewDeclaration:
    return NewDeclaration(
        action=DeclarationAction.ACCEPTED,
        provenance=Provenance.PROBE,
        company="Adventure Works",
        entry=ENTRY,
        evidence=(MATCH,),
        probe_id=probe_id,
    )


def test_a_probe_is_appended_and_read_back(store: StoreEmployerRegistry) -> None:
    proposed = store.add_probe(_probe())
    missing = store.add_probe(_probe(ProbeOutcome.NOT_FOUND, ()))

    assert store.probes() == [proposed, missing]
    assert proposed.matches == (MATCH,)
    assert proposed.probed_at == "2026-10-05T03:00:00.000Z"
    assert store.probe(proposed.id) == proposed
    assert store.probe(UUID(int=1)) is None


def test_accept_revoke_and_exclude_are_rows_never_updates(store: StoreEmployerRegistry) -> None:
    probe = store.add_probe(_probe())
    accepted = store.add_declaration(_accepted(store, probe.id))
    url = store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.ACCEPTED,
            provenance=Provenance.URL,
            company="Northwind",
            entry=WORKDAY,
        )
    )
    revoked = store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.REVOKED,
            provenance=Provenance.PROBE,
            company="Adventure Works",
            entry=ENTRY,
            entry_id=accepted.id,
        )
    )
    excluded = store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.EXCLUDED, provenance=Provenance.PROBE, company="Litware SAS"
        )
    )

    assert store.declarations() == [accepted, url, revoked, excluded]
    assert url.entry == WORKDAY  # every identifier of the kind comes back
    assert excluded.entry is None
    assert excluded.company_key == "litware sas"
    assert active_entries(store.declarations()) == (url,)


def test_a_proposal_is_decided_once_and_an_entry_revoked_once(store: StoreEmployerRegistry) -> None:
    probe = store.add_probe(_probe())
    accepted = store.add_declaration(_accepted(store, probe.id))
    revocation = NewDeclaration(
        action=DeclarationAction.REVOKED,
        provenance=Provenance.PROBE,
        company="Adventure Works",
        entry=ENTRY,
        entry_id=accepted.id,
    )
    store.add_declaration(revocation)

    with pytest.raises(StoreError):
        store.add_declaration(_accepted(store, probe.id))  # decided twice
    with pytest.raises(StoreError):
        store.add_declaration(revocation)  # revoked twice
    assert len(store.declarations()) == 2


def test_a_revocation_must_name_an_accepted_row(
    store: StoreEmployerRegistry, migrated: Engine
) -> None:
    probe = store.add_probe(_probe())
    rejected = store.add_declaration(
        NewDeclaration(
            action=DeclarationAction.REJECTED,
            provenance=Provenance.PROBE,
            company="Adventure Works",
            entry=ENTRY,
            probe_id=probe.id,
        )
    )

    with pytest.raises(EmployerRegistryAppendOnlyViolation) as raised:
        store.add_declaration(
            NewDeclaration(
                action=DeclarationAction.REVOKED,
                provenance=Provenance.PROBE,
                company="Adventure Works",
                entry=ENTRY,
                entry_id=rejected.id,
            )
        )
    assert str(raised.value) == EMPLOYER_DECLARATIONS_ENTRY_REJECTED


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("UPDATE employer_probes SET outcome = 'not_found'", EMPLOYER_PROBES_UPDATE_REJECTED),
        ("DELETE FROM employer_probes", EMPLOYER_PROBES_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO employer_probes SELECT * FROM employer_probes",
            EMPLOYER_PROBES_REPLACE_REJECTED,
        ),
        ("UPDATE employer_declarations SET name = 'x'", EMPLOYER_DECLARATIONS_UPDATE_REJECTED),
        ("DELETE FROM employer_declarations", EMPLOYER_DECLARATIONS_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO employer_declarations SELECT * FROM employer_declarations",
            EMPLOYER_DECLARATIONS_REPLACE_REJECTED,
        ),
        ("DELETE FROM probe_host_backoffs", PROBE_BACKOFFS_DELETE_REJECTED),
        ("UPDATE probe_runs SET run_key = 'x'", PROBE_RUNS_UPDATE_REJECTED),
    ],
)
def test_the_store_refuses_to_change_a_row(
    store: StoreEmployerRegistry, migrated: Engine, statement: str, expected: str
) -> None:
    probe = store.add_probe(_probe())
    store.add_declaration(_accepted(store, probe.id))
    store.add_backoff(HostBackoff("api.lever.co", 429, "2026-10-05T05:00:00.000Z"))
    store.start_run(KEY)

    with pytest.raises(EmployerRegistryAppendOnlyViolation) as raised, migrated.begin() as c:
        c.execute(text(statement))

    assert str(raised.value) == expected
    assert len(store.probes()) == 1


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        (
            "INSERT INTO employer_probes SELECT 'y', company, company_key, 'workday', slug, "
            "outcome, cause, matches, run_key, probed_at FROM employer_probes",
            "ck_employer_probes_kind",
        ),
        (
            "INSERT INTO employer_probes SELECT 'y', company, company_key, kind, slug, "
            "'proposed', cause, '[]', run_key, probed_at FROM employer_probes",
            "ck_employer_probes_matches",
        ),
        (
            "INSERT INTO employer_declarations SELECT 'y', 'revoked', provenance, NULL, NULL, "
            "company, company_key, name, entry, evidence, decided_at FROM employer_declarations",
            "ck_employer_declarations_entry_id",
        ),
        (
            "INSERT INTO employer_declarations SELECT 'y', 'edited', provenance, NULL, "
            "entry_id, company, company_key, name, entry, evidence, decided_at "
            "FROM employer_declarations",
            "ck_employer_declarations_action",
        ),
        (
            "INSERT INTO employer_declarations SELECT 'y', 'accepted', 'probe', NULL, "
            "entry_id, company, company_key, name, entry, evidence, decided_at "
            "FROM employer_declarations",
            "ck_employer_declarations_probe_id",
        ),
        (
            "INSERT INTO employer_declarations SELECT 'y', 'excluded', provenance, NULL, "
            "entry_id, company, company_key, name, entry, evidence, decided_at "
            "FROM employer_declarations",
            "ck_employer_declarations_entry",
        ),
        (
            "INSERT INTO probe_host_backoffs VALUES ('z', 'api.lever.co', 404, 'x', 'y')",
            "ck_probe_host_backoffs_status",
        ),
    ],
)
def test_the_schema_holds_its_constraints(
    store: StoreEmployerRegistry, migrated: Engine, statement: str, constraint: str
) -> None:
    probe = store.add_probe(_probe())
    store.add_declaration(_accepted(store, probe.id))

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(text(statement))


def test_back_offs_and_runs_are_kept_latest_first(store: StoreEmployerRegistry) -> None:
    assert store.backoffs() == {}
    assert store.last_run_at() is None
    store.add_backoff(HostBackoff("api.lever.co", 429, "2026-10-05T05:00:00.000Z"))
    store.add_backoff(HostBackoff("api.lever.co", 503, "2026-10-05T09:00:00.000Z"))
    first = store.start_run(KEY)
    second = store.start_run("c" * 16)

    assert store.backoffs() == {"api.lever.co": "2026-10-05T09:00:00.000Z"}
    assert first < second == store.last_run_at()


def test_retention_compacts_only_negative_probes_past_their_window(
    store: StoreEmployerRegistry, migrated: Engine
) -> None:
    store.add_probe(_probe())
    store.add_probe(_probe(ProbeOutcome.NOT_FOUND, ()))
    store.add_probe(_probe(ProbeOutcome.UNREACHABLE, ()))
    store.add_probe(_probe(ProbeOutcome.BOARD_WITHOUT_MATCH, ()))
    store.add_probe(_probe(ProbeOutcome.NOT_FOUND, ()))  # young: kept
    with migrated.begin() as connection:  # age the first four, bypassing nothing but time
        connection.execute(text("DROP TRIGGER employer_probes_no_update"))
        connection.execute(
            text(
                "UPDATE employer_probes SET probed_at = '2020-01-01T00:00:00.000Z' "
                "WHERE probed_at < '2026-10-05T03:04:00.000Z'"
            )
        )

    assert store.compact_negative_probes() == 2
    outcomes = sorted(p.outcome.value for p in store.probes())
    assert outcomes == ["board_without_match", "not_found", "proposed"]
    with pytest.raises(EmployerRegistryAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text("DELETE FROM employer_probes WHERE outcome = 'proposed'"))


def test_the_audit_secret_is_created_once_and_kept(migrated: Engine) -> None:
    settings = StoreSettings(StoreSessions(migrated))
    first = StoreAuditSecret(settings)()
    again = StoreAuditSecret(settings)()

    assert len(first) == 32
    assert first == again


@pytest.mark.parametrize(
    "call",
    [
        "add_probe",
        "probes",
        "probe",
        "add_declaration",
        "declarations",
        "backoffs",
        "last_run_at",
        "start_run",
        "compact_negative_probes",
    ],
)
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], tmp_path: Path, call: str
) -> None:
    fresh = StoreEmployerRegistry(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add_probe":
            fresh.add_probe(_probe())
        elif call == "probe":
            fresh.probe(UUID(int=1))
        elif call == "add_declaration":
            fresh.add_declaration(
                NewDeclaration(
                    action=DeclarationAction.EXCLUDED, provenance=Provenance.PROBE, company="x"
                )
            )
        elif call == "start_run":
            fresh.start_run(KEY)
        else:
            getattr(fresh, call)()


def test_an_unreadable_row_is_a_store_error(store: StoreEmployerRegistry, migrated: Engine) -> None:
    probe = store.add_probe(_probe())
    store.add_declaration(_accepted(store, probe.id))
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER employer_probes_no_update"))
        connection.execute(text("DROP TRIGGER employer_declarations_no_update"))
        connection.execute(text("UPDATE employer_probes SET matches = 'not json'"))
        connection.execute(text("UPDATE employer_declarations SET entry = '{}'"))

    with pytest.raises(StoreError, match="could not be read back"):
        store.probes()
    with pytest.raises(StoreError, match="could not be read back"):
        store.declarations()


def test_the_0031_downgrade_refuses_while_a_row_is_stored(
    store: StoreEmployerRegistry, migrated: Engine
) -> None:
    store.start_run(KEY)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0030")

    assert "probe_runs" in inspect(migrated).get_table_names()


def test_the_0031_downgrade_drops_the_empty_tables_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0030")

    tables = set(inspect(migrated).get_table_names())
    assert not tables & {
        "employer_probes",
        "employer_declarations",
        "probe_host_backoffs",
        "probe_runs",
    }
    assert run_migrations(migrated) == ("0030", "0036")
