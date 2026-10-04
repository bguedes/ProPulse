"""The Ensemble runs store (story 4.3): one unit of work, append-only rows, read back as written."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import StoreEnsembleRuns, StoreOffers, StoreSessions, run_migrations
from propulse.adapters.store.append_only import (
    ENSEMBLE_CANDIDATES_DELETE_REJECTED,
    ENSEMBLE_CANDIDATES_REPLACE_REJECTED,
    ENSEMBLE_CANDIDATES_UPDATE_REJECTED,
    ENSEMBLE_RUNS_DELETE_REJECTED,
    ENSEMBLE_RUNS_REPLACE_REJECTED,
    ENSEMBLE_RUNS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.ensemble import (
    CvCandidate,
    DiscardedCandidate,
    DiscardGate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    GatedCandidate,
    GateFailure,
    RunStatus,
)
from propulse.domain.ensemble_record import CandidateOutcome, NewEnsembleRecord, record_of
from propulse.domain.offers import Offer, RawOffer
from propulse.ports.errors import EnsembleRunsAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.ensemble import RATIONALE, decision_for

AT = datetime(2026, 10, 3, 7, 0, tzinfo=UTC)
ATS, RECRUITER, BALANCED = EnsembleAdapter
TONE = GateFailure(gate=DiscardGate.TONE, codes=("em_dash", "banned_phrase:synergy"))


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


def _ticks() -> Callable[[], datetime]:
    """A clock one minute later on each call."""
    moments: Iterator[datetime] = (AT + timedelta(minutes=n) for n in range(10_000))
    return lambda: next(moments)


@pytest.fixture
def runs(sessions: StoreSessions) -> StoreEnsembleRuns:
    return StoreEnsembleRuns(sessions, clock=_ticks())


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


def _offer(sessions: StoreSessions, native_id: str) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=native_id,
        title=f"Data Architect {native_id}",
        company=f"Example {native_id}",
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}",
        snippet="snippet",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


def _run() -> EnsembleRun:
    """ats kept, recruiter kept and picked, balanced discarded by tone: every row kind but drop."""
    cv = adapted_document()
    kept = (ATS, RECRUITER)
    return EnsembleRun(
        candidates=tuple(
            CvCandidate(adapter=a, role=a.role, cv=cv, duration_ms=1200) for a in (*kept, BALANCED)
        ),
        survivors=tuple(
            GatedCandidate(
                adapter=a,
                role=a.role,
                cv=cv,
                duration_ms=1200,
                gate_duration_ms=300,
                missing_keywords=("RAG",) if a is ATS else (),
            )
            for a in kept
        ),
        discarded=(
            DiscardedCandidate(
                adapter=BALANCED, failures=(TONE,), duration_ms=1100, gate_duration_ms=250
            ),
        ),
        decision=decision_for(kept),
        judge_duration_ms=900,
        judge_order=(RECRUITER, ATS),
    )


def _record(offer: Offer, run: EnsembleRun | None = None) -> NewEnsembleRecord:
    return record_of(run or _run(), offer_id=offer.id, run_key="a" * 16, config_version="b" * 16)


def test_a_run_and_its_candidates_round_trip_exactly(runs: StoreEnsembleRuns, offer: Offer) -> None:
    new = _record(offer)

    stored = runs.add(new)

    assert stored.model_dump(exclude={"id", "created_at"}) == new.model_dump()
    assert stored.created_at == "2026-10-03T07:00:00.000Z"
    assert runs.latest_for_offer(offer.id) == stored  # read back, never recomputed
    recruiter = stored.candidate(RECRUITER)
    assert recruiter is not None and recruiter.outcome is CandidateOutcome.KEPT
    assert recruiter.cv == adapted_document()
    assert recruiter.verdict == "The recruiter candidate reads clearly for this Offer."
    assert recruiter.factual_preservation == "enforced"
    assert stored.winner is RECRUITER and stored.rationale == RATIONALE
    discarded = stored.candidate(BALANCED)
    assert discarded is not None and discarded.failures == (TONE,) and discarded.cv is None


def test_a_run_without_a_survivor_or_a_judge_round_trips(
    runs: StoreEnsembleRuns, offer: Offer
) -> None:
    run = EnsembleRun(
        dropped=tuple(
            DroppedNode(adapter=a, reason="timeout", duration_ms=5) for a in EnsembleAdapter
        )
    )

    stored = runs.add(_record(offer, run))

    assert stored.status is RunStatus.NO_SURVIVOR and stored.winner is None
    assert [row.drop_reason for row in stored.candidates] == ["timeout"] * 3
    assert runs.latest_for_offer(offer.id) == stored


def test_a_judge_failure_round_trips_with_its_survivors_unscored(
    runs: StoreEnsembleRuns, offer: Offer
) -> None:
    run = _run().model_copy(update={"decision": None, "judge_failure": "timeout"})

    stored = runs.add(_record(offer, EnsembleRun.model_validate(run.model_dump())))

    assert stored.status is RunStatus.JUDGE_UNAVAILABLE
    assert stored.reason is not None and stored.reason.startswith("judge unavailable: timeout")
    kept = [row for row in stored.candidates if row.outcome is CandidateOutcome.KEPT]
    assert [row.verdict for row in kept] == [None, None]
    assert all(row.section_header_regularity is not None for row in kept)


def test_the_latest_run_is_the_last_written_and_reruns_are_kept(
    runs: StoreEnsembleRuns, offer: Offer
) -> None:
    assert runs.latest_for_offer(offer.id) is None
    first = runs.add(_record(offer))
    second = runs.add(_record(offer))  # the same inputs: a run of its own

    assert first.run_key == second.run_key and first.id != second.id
    assert runs.latest_for_offer(offer.id) == second


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("UPDATE ensemble_runs SET status = 'degraded'", ENSEMBLE_RUNS_UPDATE_REJECTED),
        ("DELETE FROM ensemble_runs", ENSEMBLE_RUNS_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO ensemble_runs SELECT * FROM ensemble_runs",
            ENSEMBLE_RUNS_REPLACE_REJECTED,
        ),
        (
            "UPDATE ensemble_candidates SET keyword_recall = 100",
            ENSEMBLE_CANDIDATES_UPDATE_REJECTED,
        ),
        ("DELETE FROM ensemble_candidates", ENSEMBLE_CANDIDATES_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO ensemble_candidates SELECT * FROM ensemble_candidates",
            ENSEMBLE_CANDIDATES_REPLACE_REJECTED,
        ),
    ],
)
def test_the_store_refuses_to_change_a_row(
    runs: StoreEnsembleRuns, offer: Offer, migrated: Engine, statement: str, expected: str
) -> None:
    stored = runs.add(_record(offer))

    with pytest.raises(EnsembleRunsAppendOnlyViolation) as raised, migrated.begin() as connection:
        connection.execute(text(statement))

    assert str(raised.value) == expected
    assert runs.latest_for_offer(offer.id) == stored


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        (
            "INSERT INTO ensemble_runs SELECT 'y', offer_id, run_key, config_version, 'fine', "
            "reason, winner, rationale, judge_failure, judge_duration_ms, judge_order, created_at "
            "FROM ensemble_runs",
            "ck_ensemble_runs_status",
        ),
        (
            "INSERT INTO ensemble_runs SELECT 'y', offer_id, run_key, config_version, status, "
            "NULL, winner, rationale, judge_failure, judge_duration_ms, judge_order, created_at "
            "FROM ensemble_runs",
            "ck_ensemble_runs_reason",
        ),
        (
            "INSERT INTO ensemble_runs SELECT 'y', offer_id, run_key, config_version, "
            "'degraded', printf('%.601c', 'x'), winner, rationale, judge_failure, "
            "judge_duration_ms, judge_order, created_at "
            "FROM ensemble_runs",
            "ck_ensemble_runs_reason",
        ),
        (
            "INSERT INTO ensemble_runs SELECT 'y', offer_id, run_key, config_version, status, "
            "reason, winner, rationale, 'timeout', judge_duration_ms, judge_order, created_at "
            "FROM ensemble_runs",
            "ck_ensemble_runs_judge_failure",
        ),
        (
            "INSERT INTO ensemble_runs SELECT 'y', offer_id, run_key, config_version, status, "
            "reason, winner, NULL, judge_failure, judge_duration_ms, judge_order, created_at "
            "FROM ensemble_runs",
            "ck_ensemble_runs_rationale",
        ),
        (
            "INSERT INTO ensemble_candidates SELECT 'y', run_id, 'judge', outcome, cv_document, "
            "keyword_recall, narrative_coherence, tone_alignment, section_header_regularity, "
            "factual_preservation, verdict, gate_failures, drop_reason, missing_keywords, "
            "duration_ms, gate_duration_ms FROM ensemble_candidates WHERE adapter = 'ats'",
            "ck_ensemble_candidates_adapter",
        ),
        (
            "INSERT INTO ensemble_candidates SELECT 'y', run_id, 'recruiter', outcome, "
            "cv_document, "
            "140, narrative_coherence, tone_alignment, section_header_regularity, "
            "factual_preservation, verdict, gate_failures, drop_reason, missing_keywords, "
            "duration_ms, gate_duration_ms FROM ensemble_candidates WHERE adapter = 'ats'",
            "ck_ensemble_candidates_keyword_recall",
        ),
        (
            "INSERT INTO ensemble_candidates SELECT 'y', run_id, 'recruiter', outcome, NULL, "
            "keyword_recall, narrative_coherence, tone_alignment, section_header_regularity, "
            "factual_preservation, verdict, gate_failures, drop_reason, missing_keywords, "
            "duration_ms, gate_duration_ms FROM ensemble_candidates WHERE adapter = 'ats'",
            "ck_ensemble_candidates_cv",
        ),
        (
            "INSERT INTO ensemble_candidates SELECT 'y', run_id, 'recruiter', outcome, "
            "cv_document, "
            "keyword_recall, narrative_coherence, tone_alignment, section_header_regularity, "
            "NULL, verdict, gate_failures, drop_reason, missing_keywords, "
            "duration_ms, gate_duration_ms FROM ensemble_candidates WHERE adapter = 'ats'",
            "ck_ensemble_candidates_factual",
        ),
        (
            "INSERT INTO ensemble_candidates SELECT 'y', run_id, adapter, outcome, cv_document, "
            "keyword_recall, narrative_coherence, tone_alignment, section_header_regularity, "
            "factual_preservation, verdict, gate_failures, drop_reason, missing_keywords, "
            "duration_ms, gate_duration_ms FROM ensemble_candidates WHERE adapter = 'ats'",
            "UNIQUE",
        ),
    ],
)
def test_the_schema_holds_its_constraints(
    runs: StoreEnsembleRuns, offer: Offer, migrated: Engine, statement: str, constraint: str
) -> None:
    alone = _run().model_copy(
        update={
            "candidates": _run().candidates[:1],
            "survivors": _run().survivors[:1],
            "discarded": (),
            "decision": decision_for([ATS]),
            "judge_order": (ATS,),
        }
    )
    runs.add(_record(offer, EnsembleRun.model_validate(alone.model_dump())))  # only an ats row

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(text(statement))


def test_a_failed_write_writes_nothing(
    runs: StoreEnsembleRuns, offer: Offer, migrated: Engine
) -> None:
    with migrated.begin() as connection:  # every candidate insert now fails
        connection.execute(
            text(
                "CREATE TRIGGER refuse_candidates BEFORE INSERT ON ensemble_candidates "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )

    with pytest.raises(StoreError):
        runs.add(_record(offer))

    with migrated.connect() as connection:
        stored = connection.execute(text("SELECT count(*) FROM ensemble_runs")).scalar()
    assert stored == 0  # the run went with its candidates


@pytest.mark.parametrize("call", ["add", "latest"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = StoreEnsembleRuns(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(_record(offer))
        else:
            fresh.latest_for_offer(offer.id)


def test_an_unreadable_row_is_a_store_error(
    runs: StoreEnsembleRuns, offer: Offer, migrated: Engine
) -> None:
    runs.add(_record(offer))
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER ensemble_runs_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE ensemble_runs SET status = 'fine'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        runs.latest_for_offer(offer.id)


def test_the_0027_downgrade_refuses_while_a_run_is_stored(
    runs: StoreEnsembleRuns, offer: Offer, migrated: Engine
) -> None:
    runs.add(_record(offer))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0026")

    assert "ensemble_runs" in inspect(migrated).get_table_names()


def test_the_0027_downgrade_drops_the_empty_tables_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0026")

    tables = set(inspect(migrated).get_table_names())
    assert not tables & {"ensemble_runs", "ensemble_candidates"}
    assert run_migrations(migrated) == ("0026", "0027")
    assert {"ensemble_runs", "ensemble_candidates"} <= set(inspect(migrated).get_table_names())


def test_each_offer_reads_back_its_own_latest_run(
    runs: StoreEnsembleRuns, sessions: StoreSessions, offer: Offer
) -> None:
    other = _offer(sessions, "4444")
    assert other.id != offer.id
    mine = runs.add(_record(offer))
    theirs = runs.add(_record(other))

    assert runs.latest_for_offer(offer.id) == mine
    assert runs.latest_for_offer(other.id) == theirs
    assert runs.latest_for_offer(UUID(int=99)) is None


def test_the_latest_run_is_the_latest_dated_then_the_last_written(
    sessions: StoreSessions, offer: Offer
) -> None:
    moments = iter((AT + timedelta(minutes=5), AT))  # the second write is dated earlier
    runs = StoreEnsembleRuns(sessions, clock=lambda: next(moments))
    first = runs.add(_record(offer))
    runs.add(_record(offer))

    assert runs.latest_for_offer(offer.id) == first


def test_the_order_shown_to_the_judge_and_its_failure_round_trip(
    runs: StoreEnsembleRuns, offer: Offer
) -> None:
    stored = runs.add(_record(offer))

    assert stored.judge_order == (RECRUITER, ATS)
    assert runs.latest_for_offer(offer.id) == stored


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ensemble_candidates SET factual_preservation = 'assumed' WHERE adapter = 'ats'",
        "UPDATE ensemble_candidates SET cv_document = NULL WHERE adapter = 'ats'",
        "UPDATE ensemble_candidates SET section_header_regularity = NULL WHERE adapter = 'ats'",
    ],
)
def test_a_kept_row_that_is_not_as_written_is_a_store_error(
    runs: StoreEnsembleRuns, offer: Offer, migrated: Engine, statement: str
) -> None:
    runs.add(_record(offer))
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER ensemble_candidates_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text(statement))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        runs.latest_for_offer(offer.id)
