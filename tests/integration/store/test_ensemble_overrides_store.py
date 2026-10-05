"""Story 4.5 in the store: the append-only overrides (0029) and the adaptation adopting each."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    StoreAdaptations,
    StoreApplications,
    StoreEnsembleOverrides,
    StoreEnsembleRuns,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    ENSEMBLE_OVERRIDES_DELETE_REJECTED,
    ENSEMBLE_OVERRIDES_OFFER_REJECTED,
    ENSEMBLE_OVERRIDES_REPLACE_REJECTED,
    ENSEMBLE_OVERRIDES_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.adaptation import NewAdaptation, run_key
from propulse.domain.applications import Application
from propulse.domain.ensemble import (
    CvCandidate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    GatedCandidate,
    ensemble_run_key_of,
)
from propulse.domain.ensemble_override import NewEnsembleOverride
from propulse.domain.ensemble_record import EnsembleRecord, record_of
from propulse.domain.offers import Offer, RawOffer
from propulse.pipeline.ensemble_override import EnsembleOverrides
from propulse.ports.errors import (
    EnsembleRunsAppendOnlyViolation,
    OverrideStale,
    StoreError,
    StoreUnavailable,
)
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.ensemble import decision_for, inputs_for
from tests.fixtures.scoring import MemoryLedger

AT = datetime(2026, 10, 3, 7, 0, tzinfo=UTC)
CACHE_KEY = "b" * 16
ATS, RECRUITER, BALANCED = EnsembleAdapter
FIRST, SECOND = "c" * 16, "e" * 16


def _nothing() -> None:
    return None


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


def _ticks() -> Callable[[], datetime]:
    moments: Iterator[datetime] = (AT + timedelta(minutes=n) for n in range(10_000))
    return lambda: next(moments)


def _add_offer(sessions: StoreSessions, native: str) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=native,
        title=f"GenAI Architect {native}",
        company=f"Acme {native}",
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native}",
        snippet="snippet",
    )
    return StoreOffers(sessions).add(raw, hydration="pasted", description="We build RAG.").offer


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    return _add_offer(sessions, "4545")


@pytest.fixture
def application(sessions: StoreSessions, offer: Offer) -> Application:
    found = StoreApplications(sessions).for_offer(offer.id)
    assert found is not None
    return found


def _store_run(sessions: StoreSessions, offer: Offer) -> EnsembleRecord:
    """A stored run (its candidates are not what the store checks here)."""
    nodes = tuple(DroppedNode(adapter=adapter, reason="timeout") for adapter in EnsembleAdapter)
    new = record_of(
        EnsembleRun(dropped=nodes), offer_id=offer.id, run_key="a" * 16, config_version="d" * 16
    )
    return StoreEnsembleRuns(sessions).add(new)


@pytest.fixture
def run(sessions: StoreSessions, offer: Offer) -> EnsembleRecord:
    return _store_run(sessions, offer)


@pytest.fixture
def overrides(sessions: StoreSessions) -> StoreEnsembleOverrides:
    return StoreEnsembleOverrides(sessions, clock=_ticks())


def _pair(
    application: Application,
    run: EnsembleRecord,
    key: str = FIRST,
    to: EnsembleAdapter = RECRUITER,
    origin: EnsembleAdapter | None = ATS,
) -> tuple[NewEnsembleOverride, NewAdaptation]:
    """An override of ``run`` and the adaptation adopting it, under ``key``."""
    override = NewEnsembleOverride(
        application_id=application.id,
        offer_id=application.offer_id,
        ensemble_run_id=run.id,
        from_adapter=origin,
        to_adapter=to,
        adaptation_run_key=key,
    )
    adoption = NewAdaptation(
        run_key=key,
        cache_key=CACHE_KEY,
        offer_id=run.offer_id,
        cv_document=adapted_document(),
        target_language="en",
        cv_version=1,
        prompt_version="p",
        source="ensemble",
        ensemble_run_id=run.id,
        ensemble_winner=to.value,
        ensemble_overridden=override.overrules,
        ensemble_unjudged=override.unjudged,
    )
    return override, adoption


def test_an_override_and_its_adoption_are_stored_together_and_read_back(
    sessions: StoreSessions,
    overrides: StoreEnsembleOverrides,
    application: Application,
    run: EnsembleRecord,
) -> None:
    new, adoption = _pair(application, run)

    stored, adopted = overrides.add(new, adoption, verify=_nothing)

    assert stored.model_dump(exclude={"id", "chosen_at"}) == new.model_dump()
    assert stored.chosen_at == "2026-10-03T07:00:00.000Z"
    assert adopted.ensemble_overridden is True and adopted.created_at == stored.chosen_at
    assert adopted.run_key == stored.adaptation_run_key
    assert overrides.latest_for_run(run.id) == stored
    assert StoreAdaptations(sessions).latest_cached(CACHE_KEY) == adopted  # every reader's


def test_a_runs_latest_override_is_its_last(
    overrides: StoreEnsembleOverrides, application: Application, run: EnsembleRecord
) -> None:
    overrides.add(*_pair(application, run), verify=_nothing)
    back, adopted = overrides.add(*_pair(application, run, SECOND, ATS), verify=_nothing)

    assert overrides.latest_for_run(run.id) == back
    assert back.to_adapter is ATS and not back.overrules
    assert not adopted.ensemble_overridden and not adopted.ensemble_unjudged


def test_without_a_judge_winner_the_override_names_no_origin(
    overrides: StoreEnsembleOverrides, application: Application, run: EnsembleRecord
) -> None:
    stored, adopted = overrides.add(
        *_pair(application, run, to=BALANCED, origin=None), verify=_nothing
    )

    assert stored.from_adapter is None and stored.unjudged
    assert adopted.ensemble_unjudged and not adopted.ensemble_overridden
    assert overrides.latest_for_run(run.id) == stored


def test_a_run_without_an_override_reads_none(
    overrides: StoreEnsembleOverrides, run: EnsembleRecord
) -> None:
    assert overrides.latest_for_run(run.id) is None


def test_the_check_runs_inside_the_unit_and_its_refusal_writes_nothing(
    sessions: StoreSessions,
    overrides: StoreEnsembleOverrides,
    application: Application,
    run: EnsembleRecord,
) -> None:
    def refuse() -> None:
        raise OverrideStale(1)

    with pytest.raises(OverrideStale):
        overrides.add(*_pair(application, run), verify=refuse)

    assert overrides.latest_for_run(run.id) is None
    assert StoreAdaptations(sessions).latest_cached(CACHE_KEY) is None


@pytest.mark.parametrize(
    "change",
    [
        {"ensemble_winner": "balanced"},  # another adapter than the one chosen
        {"run_key": SECOND},  # another adaptation than the one named
        {"ensemble_overridden": False},  # overruling the Judge, not marked so
        {"ensemble_overridden": False, "ensemble_unjudged": True},  # a Judge's pick, unjudged
    ],
)
def test_an_adoption_that_does_not_match_the_override_is_refused(
    overrides: StoreEnsembleOverrides,
    application: Application,
    run: EnsembleRecord,
    change: dict[str, object],
) -> None:
    override, adoption = _pair(application, run)
    wrong = NewAdaptation.model_validate(adoption.model_dump() | change)

    with pytest.raises(StoreError, match="does not match"):
        overrides.add(override, wrong, verify=_nothing)

    assert overrides.latest_for_run(run.id) is None


def test_an_adoption_marked_overridden_back_to_the_judge_is_refused(
    overrides: StoreEnsembleOverrides, application: Application, run: EnsembleRecord
) -> None:
    override, adoption = _pair(application, run, to=ATS)
    marked = adoption.model_copy(update={"ensemble_overridden": True})  # to == from

    with pytest.raises(StoreError, match="does not match"):
        overrides.add(override, marked, verify=_nothing)


def test_an_adoption_that_cannot_be_written_leaves_no_override(
    overrides: StoreEnsembleOverrides, application: Application, run: EnsembleRecord
) -> None:
    overrides.add(*_pair(application, run), verify=_nothing)

    with pytest.raises(StoreError):  # the run key is taken: the whole unit rolls back
        overrides.add(*_pair(application, run, to=BALANCED), verify=_nothing)

    latest = overrides.latest_for_run(run.id)
    assert latest is not None and latest.to_adapter is RECRUITER


def test_the_database_refuses_an_override_of_another_offers_run(
    sessions: StoreSessions,
    overrides: StoreEnsembleOverrides,
    application: Application,
) -> None:
    other = _store_run(sessions, _add_offer(sessions, "4646"))
    override, adoption = _pair(application, other)
    ours = adoption.model_copy(update={"offer_id": application.offer_id})

    with pytest.raises(EnsembleRunsAppendOnlyViolation, match=ENSEMBLE_OVERRIDES_OFFER_REJECTED):
        overrides.add(override, ours, verify=_nothing)


def test_the_database_refuses_an_override_against_another_offers_application(
    sessions: StoreSessions,
    overrides: StoreEnsembleOverrides,
    run: EnsembleRecord,
) -> None:
    stranger = StoreApplications(sessions).for_offer(_add_offer(sessions, "4747").id)
    assert stranger is not None
    override, adoption = _pair(stranger, run)
    claimed = override.model_copy(update={"offer_id": run.offer_id})

    with pytest.raises(EnsembleRunsAppendOnlyViolation, match=ENSEMBLE_OVERRIDES_OFFER_REJECTED):
        overrides.add(claimed, adoption, verify=_nothing)


def test_the_overrides_are_indexed_by_application(migrated: Engine) -> None:
    indexes = {
        index["name"]: index["column_names"]
        for index in inspect(migrated).get_indexes("ensemble_overrides")
    }

    assert indexes["ix_ensemble_overrides_application_id"] == ["application_id"]
    assert indexes["ix_ensemble_overrides_run_id"] == ["ensemble_run_id", "id"]


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE ensemble_overrides SET to_adapter = 'ats'", ENSEMBLE_OVERRIDES_UPDATE_REJECTED),
        ("DELETE FROM ensemble_overrides", ENSEMBLE_OVERRIDES_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO ensemble_overrides SELECT * FROM ensemble_overrides",
            ENSEMBLE_OVERRIDES_REPLACE_REJECTED,
        ),
    ],
)
def test_overrides_are_append_only(
    overrides: StoreEnsembleOverrides,
    application: Application,
    run: EnsembleRecord,
    migrated: Engine,
    statement: str,
    message: str,
) -> None:
    overrides.add(*_pair(application, run), verify=_nothing)

    with pytest.raises(EnsembleRunsAppendOnlyViolation, match=message), migrated.begin() as c:
        c.execute(text(statement))

    assert overrides.latest_for_run(run.id) is not None


@pytest.mark.parametrize(
    "values",
    [
        "'x', :app, :offer, :run, 'ats', 'nobody', :key, 't'",  # an unknown chosen adapter
        "'x', :app, :offer, :run, 'judge', 'ats', :key, 't'",  # an unknown Judge winner
    ],
)
def test_the_database_refuses_an_unknown_adapter(
    application: Application, run: EnsembleRecord, migrated: Engine, values: str
) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text(f"INSERT INTO ensemble_overrides VALUES ({values})"),
            {
                "app": str(application.id),
                "offer": str(application.offer_id),
                "run": str(run.id),
                "key": FIRST,
            },
        )


@pytest.mark.parametrize(
    "flags",
    [
        "'baseline', NULL, NULL, 1, 0",  # a baseline overridden
        "'baseline', NULL, NULL, 0, 1",  # a baseline unjudged
    ],
)
def test_the_database_refuses_a_chosen_baseline(offer: Offer, migrated: Engine, flags: str) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptations VALUES ('y', :offer, :key, :key, :cv, 'en', 1, 'p', "
                f"'t', '[]', '[]', {flags})"
            ),
            {"offer": str(offer.id), "key": CACHE_KEY, "cv": adapted_document().model_dump_json()},
        )


def test_the_database_refuses_a_candidate_both_overridden_and_unjudged(
    offer: Offer, run: EnsembleRecord, migrated: Engine
) -> None:
    with pytest.raises(IntegrityError), migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptations VALUES ('y', :offer, :key, :key, :cv, 'en', 1, 'p', "
                "'t', '[]', '[]', 'ensemble', :run, 'ats', 1, 1)"
            ),
            {
                "offer": str(offer.id),
                "key": CACHE_KEY,
                "cv": adapted_document().model_dump_json(),
                "run": str(run.id),
            },
        )


def test_an_unreadable_row_is_a_store_error(
    overrides: StoreEnsembleOverrides,
    application: Application,
    run: EnsembleRecord,
    migrated: Engine,
) -> None:
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO ensemble_overrides VALUES "
                "('not-a-uuid', :app, :offer, :run, NULL, 'ats', :key, 't')"
            ),
            {
                "app": str(application.id),
                "offer": str(application.offer_id),
                "run": str(run.id),
                "key": FIRST,
            },
        )

    with pytest.raises(StoreError, match="could not be read back"):
        overrides.latest_for_run(run.id)


@pytest.mark.parametrize("call", ["add", "latest"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine],
    application: Application,
    run: EnsembleRecord,
    tmp_path: Path,
    call: str,
) -> None:
    fresh = StoreEnsembleOverrides(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(*_pair(application, run), verify=_nothing)
        else:
            fresh.latest_for_run(run.id)


# ------------------------------------------------------------------------------ the race


def _judged_run(sessions: StoreSessions, offer: Offer) -> EnsembleRecord:
    """A run on ``offer``'s current inputs (as :func:`inputs_for` gives them), ats winning."""
    adapters = list(EnsembleAdapter)
    judged = EnsembleRun(
        candidates=tuple(
            CvCandidate(adapter=a, role=a.role, cv=adapted_document(), duration_ms=10)
            for a in adapters
        ),
        survivors=tuple(
            GatedCandidate(adapter=a, role=a.role, cv=adapted_document(), duration_ms=10)
            for a in adapters
        ),
        decision=decision_for(adapters, ATS),
    )
    digest = inputs_for(offer).input_hash()
    new = record_of(
        judged,
        offer_id=offer.id,
        run_key=ensemble_run_key_of(offer.id, digest, "d" * 16),
        config_version="d" * 16,
    )
    return StoreEnsembleRuns(sessions).add(new)


def test_a_newer_run_stored_between_the_read_and_the_write_refuses_the_choice(
    sessions: StoreSessions, offer: Offer
) -> None:
    runs = StoreEnsembleRuns(sessions)
    shown = _judged_run(sessions, offer)
    reads: list[EnsembleRecord | None] = []

    def latest(offer_id: object) -> EnsembleRecord | None:
        found = runs.latest_for_offer(offer.id)
        if not reads:  # after the first read, before the write: a newer run is stored
            _judged_run(sessions, offer)
        reads.append(found)
        return found

    service = EnsembleOverrides(
        lambda ref: offer,
        latest,
        StoreEnsembleOverrides(sessions),
        StoreApplications(sessions),
        StoreAdaptations(sessions),
        MemoryLedger(),
        inputs_of=inputs_for,
        adapt_config="f" * 16,
        prompt_versions=lambda: dict.fromkeys(EnsembleAdapter, "p" * 16),
    )

    with pytest.raises(OverrideStale):
        service.choose(offer.id, shown.id, RECRUITER)

    assert len(reads) == 2 and reads[0] == shown and reads[1] != shown
    assert StoreEnsembleOverrides(sessions).latest_for_run(shown.id) is None
    cache_key = run_key(offer.id, inputs_for(offer).input_hash(), "f" * 16)
    assert StoreAdaptations(sessions).latest_cached(cache_key) is None


def test_without_a_race_the_same_service_records_the_choice(
    sessions: StoreSessions, offer: Offer
) -> None:
    shown = _judged_run(sessions, offer)
    service = EnsembleOverrides(
        lambda ref: offer,
        StoreEnsembleRuns(sessions).latest_for_offer,
        StoreEnsembleOverrides(sessions),
        StoreApplications(sessions),
        StoreAdaptations(sessions),
        MemoryLedger(),
        inputs_of=inputs_for,
        adapt_config="f" * 16,
        prompt_versions=lambda: dict.fromkeys(EnsembleAdapter, "p" * 16),
    )

    _, _, stored = service.choose(offer.id, shown.id, RECRUITER)

    assert service.live(offer, shown) is RECRUITER
    assert stored.adaptation_run_key != shown.run_key


# ------------------------------------------------------------------------------ 0029


def _still_at_0029(engine: Engine) -> None:
    """The refused downgrade rolled back whole: the head revision, the table, the columns."""
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == "0032"
    assert "ensemble_overrides" in inspect(engine).get_table_names()
    columns = {column["name"] for column in inspect(engine).get_columns("adaptations")}
    assert {"ensemble_overridden", "ensemble_unjudged"} <= columns


def test_the_0029_downgrade_refuses_while_an_override_is_stored(
    overrides: StoreEnsembleOverrides,
    application: Application,
    run: EnsembleRecord,
    migrated: Engine,
) -> None:
    overrides.add(*_pair(application, run, to=ATS), verify=_nothing)  # its adoption: no flag

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0028")

    _still_at_0029(migrated)


@pytest.mark.parametrize("origin", [ATS, None])
def test_the_0029_downgrade_refuses_while_an_adaptation_is_marked_chosen(
    sessions: StoreSessions,
    application: Application,
    run: EnsembleRecord,
    migrated: Engine,
    origin: EnsembleAdapter | None,
) -> None:
    StoreAdaptations(sessions).add(_pair(application, run, origin=origin)[1])

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0028")

    _still_at_0029(migrated)


def test_the_0029_downgrade_drops_what_it_added_and_upgrades_again(
    sessions: StoreSessions, application: Application, run: EnsembleRecord, migrated: Engine
) -> None:
    StoreAdaptations(sessions).add(_pair(application, run, to=ATS)[1])  # no flag: no loss

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0028")

    assert "ensemble_overrides" not in inspect(migrated).get_table_names()
    columns = {column["name"] for column in inspect(migrated).get_columns("adaptations")}
    assert not columns & {"ensemble_overridden", "ensemble_unjudged"}
    assert run_migrations(migrated) == ("0028", "0032")
    current = StoreAdaptations(sessions).latest_cached(CACHE_KEY)
    assert current is not None and current.adopted and not current.chosen
