"""Story 4.3b in the store: an adaptation's source (0028), and the append-only fallbacks."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    StoreAdaptations,
    StoreEnsembleFallbacks,
    StoreEnsembleRuns,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    ENSEMBLE_FALLBACKS_DELETE_REJECTED,
    ENSEMBLE_FALLBACKS_REPLACE_REJECTED,
    ENSEMBLE_FALLBACKS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.adaptation import NewAdaptation
from propulse.domain.ensemble import DroppedNode, EnsembleAdapter, EnsembleRun
from propulse.domain.ensemble_adoption import NewEnsembleFallback
from propulse.domain.ensemble_record import EnsembleRecord, record_of
from propulse.domain.offers import Offer, RawOffer
from propulse.ports.errors import EnsembleRunsAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.adaptation import adapted_document

AT = datetime(2026, 10, 3, 7, 0, tzinfo=UTC)
BASELINE_KEY = "b" * 16
ADOPTED_KEY = "c" * 16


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


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id="4343",
        title="GenAI Architect",
        company="Acme",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4343",
        snippet="snippet",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


@pytest.fixture
def run(sessions: StoreSessions, offer: Offer) -> EnsembleRecord:
    """A stored run with no survivor."""
    nodes = tuple(DroppedNode(adapter=adapter, reason="timeout") for adapter in EnsembleAdapter)
    new = record_of(
        EnsembleRun(dropped=nodes), offer_id=offer.id, run_key="a" * 16, config_version="d" * 16
    )
    return StoreEnsembleRuns(sessions).add(new)


@pytest.fixture
def fallbacks(sessions: StoreSessions) -> StoreEnsembleFallbacks:
    return StoreEnsembleFallbacks(sessions, clock=_ticks())


def _adaptation(offer: Offer, key: str, **changes: object) -> NewAdaptation:
    fields: dict[str, object] = {
        "run_key": key,
        "cache_key": BASELINE_KEY,
        "offer_id": offer.id,
        "cv_document": adapted_document(),
        "target_language": "en",
        "cv_version": 1,
        "prompt_version": "p",
    }
    return NewAdaptation.model_validate({**fields, **changes})


def test_an_adopted_winner_round_trips_with_its_source(
    sessions: StoreSessions, offer: Offer, run: EnsembleRecord
) -> None:
    adaptations = StoreAdaptations(sessions, clock=_ticks())
    baseline = adaptations.add(_adaptation(offer, BASELINE_KEY))
    won = _adaptation(
        offer,
        ADOPTED_KEY,
        missing_keywords=("Kubernetes",),
        source="ensemble",
        ensemble_run_id=run.id,
        ensemble_winner="recruiter",
    )

    stored = adaptations.add(won)

    assert baseline.source == "baseline" and baseline.ensemble_run_id is None
    assert stored.model_dump(exclude={"created_at"}) == won.model_dump()
    assert adaptations.latest_cached(BASELINE_KEY) == stored  # every reader reads the winner


def test_a_row_stored_before_0028_reads_back_as_the_baselines(
    sessions: StoreSessions, offer: Offer, migrated: Engine
) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0027")
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO adaptations VALUES ('old', :offer, :key, :key, :cv, 'en', 1, 'p', "
                "'2026-10-02T00:00:00.000Z', '[]', '[]')"
            ),
            {
                "offer": str(offer.id),
                "key": BASELINE_KEY,
                "cv": adapted_document().model_dump_json(),
            },
        )

    assert run_migrations(migrated) == ("0027", "0029")
    current = StoreAdaptations(sessions).current(offer.id)
    assert current is not None and current.source == "baseline"
    assert current.ensemble_run_id is None and current.ensemble_winner is None


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE adaptations SET source = 'judge'",
        "UPDATE adaptations SET ensemble_winner = 'judge'",
        "UPDATE adaptations SET source = 'ensemble'",
        "UPDATE adaptations SET ensemble_run_id = 'r', ensemble_winner = 'ats'",
    ],
)
def test_the_source_columns_are_checked(
    sessions: StoreSessions, offer: Offer, migrated: Engine, statement: str
) -> None:
    StoreAdaptations(sessions).add(_adaptation(offer, BASELINE_KEY))
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER adaptations_no_update"))

    with pytest.raises(IntegrityError, match="CHECK constraint failed"), migrated.begin() as c:
        c.execute(text(statement))


def test_a_fallback_round_trips_and_the_latest_is_read_by_adaptation(
    fallbacks: StoreEnsembleFallbacks, offer: Offer, run: EnsembleRecord
) -> None:
    first = fallbacks.add(
        NewEnsembleFallback(
            offer_id=offer.id,
            adaptation_run_key=BASELINE_KEY,
            ensemble_run_id=run.id,
            reason="no candidate survived: ats dropped: timeout",
        )
    )
    latest = fallbacks.add(
        NewEnsembleFallback(
            offer_id=offer.id, adaptation_run_key=BASELINE_KEY, reason="the cost cap refused a call"
        )
    )
    other = fallbacks.add(
        NewEnsembleFallback(
            offer_id=offer.id, adaptation_run_key="e" * 16, reason="the store failed"
        )
    )

    assert first.ensemble_run_id == run.id and first.created_at == "2026-10-03T07:00:00.000Z"
    assert latest.ensemble_run_id is None
    assert fallbacks.latest_for(BASELINE_KEY) == latest
    assert fallbacks.latest_for("e" * 16) == other
    assert fallbacks.latest_for("f" * 16) is None


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE ensemble_fallbacks SET reason = 'changed'", ENSEMBLE_FALLBACKS_UPDATE_REJECTED),
        ("DELETE FROM ensemble_fallbacks", ENSEMBLE_FALLBACKS_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO ensemble_fallbacks "
            "SELECT id, offer_id, adaptation_run_key, NULL, 'x', created_at "
            "FROM ensemble_fallbacks",
            ENSEMBLE_FALLBACKS_REPLACE_REJECTED,
        ),
    ],
)
def test_the_fallbacks_are_append_only(
    fallbacks: StoreEnsembleFallbacks,
    offer: Offer,
    migrated: Engine,
    statement: str,
    message: str,
) -> None:
    fallbacks.add(
        NewEnsembleFallback(offer_id=offer.id, adaptation_run_key=BASELINE_KEY, reason="why")
    )

    with pytest.raises(EnsembleRunsAppendOnlyViolation, match=message), migrated.begin() as c:
        c.execute(text(statement))


def test_an_unreadable_fallback_is_a_store_error(
    fallbacks: StoreEnsembleFallbacks, offer: Offer, migrated: Engine
) -> None:
    fallbacks.add(
        NewEnsembleFallback(offer_id=offer.id, adaptation_run_key=BASELINE_KEY, reason="why")
    )
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER ensemble_fallbacks_no_update"))
        connection.execute(text("UPDATE ensemble_fallbacks SET reason = 'a' || char(10) || 'b'"))

    with pytest.raises(StoreError, match="could not be read back"):
        fallbacks.latest_for(BASELINE_KEY)


@pytest.mark.parametrize("call", ["add", "latest"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = StoreEnsembleFallbacks(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(
                NewEnsembleFallback(offer_id=offer.id, adaptation_run_key=BASELINE_KEY, reason="w")
            )
        else:
            fresh.latest_for(BASELINE_KEY)


def _still_at_head(engine: Engine) -> None:
    """The refused downgrade rolled back whole: the head revision, the table, the columns."""
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == "0029"
    assert "ensemble_fallbacks" in inspect(engine).get_table_names()
    columns = {column["name"] for column in inspect(engine).get_columns("adaptations")}
    assert {"source", "ensemble_run_id", "ensemble_winner"} <= columns


def test_the_0028_downgrade_refuses_while_a_fallback_is_stored(
    sessions: StoreSessions,
    fallbacks: StoreEnsembleFallbacks,
    offer: Offer,
    run: EnsembleRecord,
    migrated: Engine,
) -> None:
    fallbacks.add(
        NewEnsembleFallback(offer_id=offer.id, adaptation_run_key=BASELINE_KEY, reason="why")
    )

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0027")

    _still_at_head(migrated)


def test_the_0028_downgrade_refuses_while_an_adaptation_is_a_winner(
    sessions: StoreSessions, offer: Offer, run: EnsembleRecord, migrated: Engine
) -> None:
    StoreAdaptations(sessions).add(
        _adaptation(
            offer,
            ADOPTED_KEY,
            source="ensemble",
            ensemble_run_id=run.id,
            ensemble_winner="ats",
        )
    )

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0027")

    _still_at_head(migrated)
    current = StoreAdaptations(sessions).current(offer.id)
    assert current is not None and current.adopted


def test_the_0028_downgrade_drops_what_it_added_and_upgrades_again(
    sessions: StoreSessions, offer: Offer, migrated: Engine
) -> None:
    StoreAdaptations(sessions).add(_adaptation(offer, BASELINE_KEY))  # a baseline is no loss

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0027")

    assert "ensemble_fallbacks" not in inspect(migrated).get_table_names()
    columns = {column["name"] for column in inspect(migrated).get_columns("adaptations")}
    assert not columns & {"source", "ensemble_run_id", "ensemble_winner"}
    assert run_migrations(migrated) == ("0027", "0029")
    current = StoreAdaptations(sessions).current(offer.id)
    assert current is not None and current.source == "baseline"
