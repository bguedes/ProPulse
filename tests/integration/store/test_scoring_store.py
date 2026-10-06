"""The scoring store: ``criteria_versions`` and ``offer_scores``, append-only and encrypted."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, delete, event, inspect, text, update

from propulse.adapters.store import (
    CriteriaVersionRow,
    OfferScoreRow,
    StoreCriteria,
    StoreInputs,
    StoreOffers,
    StoreScores,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.ids import uuid7
from propulse.domain.inputs import NewInputVersion
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.scorable import text_hash
from propulse.domain.scoring import Criteria
from propulse.ports.errors import ScoringAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.scoring import CRITERIA, cv_version, new_score

MARKER = "PROPULSE-RATIONALE-7f1"
CLOCK = datetime(2026, 9, 24, 8, 0, tzinfo=UTC)


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def criteria(sessions: StoreSessions) -> StoreCriteria:
    return StoreCriteria(sessions, clock=lambda: CLOCK)


@pytest.fixture
def scores(sessions: StoreSessions) -> StoreScores:
    return StoreScores(sessions, clock=lambda: CLOCK)


@pytest.fixture
def offers(sessions: StoreSessions) -> StoreOffers:
    return StoreOffers(sessions, clock=lambda: CLOCK)


def _offer(offers: StoreOffers, number: int) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id=f"https://example.com/{number}",
        title=f"Architect {number}",
        company="Corp",
        listing_url=f"https://example.com/{number}",
        snippet="text",
    )
    return offers.add(raw, hydration="pasted", description="text").offer


def test_criteria_versions_are_numbered_and_the_latest_is_current(criteria: StoreCriteria) -> None:
    assert criteria.current() is None

    first = criteria.add(CRITERIA)
    second = criteria.add(Criteria(working_languages=("en",), seniority="lead"))

    assert (first.version, second.version) == (1, 2)
    assert first.created_at == "2026-09-24T08:00:00.000Z"
    assert criteria.current() == second
    assert first.criteria == CRITERIA


def test_scores_append_and_the_latest_row_is_current(
    scores: StoreScores, offers: StoreOffers
) -> None:
    one, two, three = (_offer(offers, number) for number in (1, 2, 3))
    old = scores.add(new_score(one.id, score=40, key="a" * 16, text=one))
    newer = scores.add(
        new_score(one.id, score=90, key="b" * 16, text=one).model_copy(
            update={"cache_key": "a" * 16}
        )
    )
    other = scores.add(new_score(two.id, score=70, text=two))

    assert newer.created_at == "2026-09-24T08:00:00.000Z"
    assert scores.current([one.id, two.id, three.id]) == {one.id: newer, two.id: other}
    assert scores.current([]) == {}
    assert scores.latest_cached("a" * 16) == newer
    assert scores.latest_cached("f" * 16) is None
    assert scores.stale_or_unscored() == [three.id]  # no criteria nor CV stored: none stale
    assert old.matched == ("RAG",) and old.required_languages == ("en",)


def test_the_first_scoring_of_a_text_is_found_by_its_hash(
    sessions: StoreSessions, offers: StoreOffers
) -> None:
    ticks = iter(["2026-09-24T08:00:00", "2026-09-25T08:00:00", "2026-09-26T08:00:00"])
    clocked = StoreScores(sessions, clock=lambda: datetime.fromisoformat(next(ticks) + "+00:00"))
    one = _offer(offers, 1)
    clocked.add(new_score(one.id, score=40))  # stored before text hashes
    clocked.add(new_score(one.id, score=60, text=one))
    clocked.add(new_score(one.id, score=70, text=one))

    assert clocked.first_scored_at(one.id, text_hash(one)) == "2026-09-25T08:00:00.000Z"
    assert clocked.first_scored_at(one.id, "f" * 16) is None


def test_a_run_key_is_written_once(scores: StoreScores, offers: StoreOffers) -> None:
    item = _offer(offers, 1)
    scores.add(new_score(item.id, key="c" * 16))

    with pytest.raises(StoreError):
        scores.add(new_score(item.id, key="c" * 16))


def test_a_score_needs_a_stored_offer(scores: StoreScores) -> None:
    with pytest.raises(StoreError):
        scores.add(new_score(uuid7()))


@pytest.mark.parametrize(
    "statement",
    [
        update(OfferScoreRow).values(score=100),
        delete(OfferScoreRow),
        update(CriteriaVersionRow).values(criteria="{}"),
        delete(CriteriaVersionRow),
    ],
)
def test_both_tables_are_append_only(
    scores: StoreScores,
    criteria: StoreCriteria,
    offers: StoreOffers,
    migrated: Engine,
    statement: object,
) -> None:
    criteria.add(CRITERIA)
    scores.add(new_score(_offer(offers, 1).id))

    with pytest.raises(ScoringAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(statement)  # type: ignore[call-overload]


@pytest.mark.parametrize("table", ["offer_scores", "criteria_versions"])
def test_insert_or_replace_cannot_overwrite(
    scores: StoreScores,
    criteria: StoreCriteria,
    offers: StoreOffers,
    migrated: Engine,
    table: str,
) -> None:
    criteria.add(CRITERIA)
    scores.add(new_score(_offer(offers, 1).id))

    with pytest.raises(ScoringAppendOnlyViolation), migrated.begin() as connection:
        connection.execute(text(f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}"))


def test_the_rationale_is_encrypted_at_rest(
    scores: StoreScores, offers: StoreOffers, db_path: Path
) -> None:
    scores.add(new_score(_offer(offers, 1).id))

    for path in db_path.parent.glob("propulse.db*"):
        assert MARKER.encode() not in path.read_bytes()


@pytest.mark.parametrize("table", ["criteria_versions", "offer_scores"])
def test_the_0007_downgrade_refuses_while_either_table_holds_a_row(
    criteria: StoreCriteria,
    scores: StoreScores,
    offers: StoreOffers,
    migrated: Engine,
    table: str,
) -> None:
    if table == "criteria_versions":
        criteria.add(CRITERIA)
    else:
        scores.add(new_score(_offer(offers, 1).id))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0006")

    assert {"criteria_versions", "offer_scores"} <= set(inspect(migrated).get_table_names())


def test_the_0007_downgrade_drops_empty_tables(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0006")

    assert not {"criteria_versions", "offer_scores"} & set(inspect(migrated).get_table_names())
    assert run_migrations(migrated) == ("0006", "0038")


@pytest.mark.parametrize("call", ["criteria", "add_criteria", "scores", "stale", "cached"])
def test_an_unusable_store_is_unavailable(make_engine: Callable[..., Engine], call: str) -> None:
    sessions = StoreSessions(make_engine())  # never migrated: no tables
    store_criteria, store_scores = StoreCriteria(sessions), StoreScores(sessions)
    with pytest.raises(StoreUnavailable):
        if call == "criteria":
            store_criteria.current()
        elif call == "add_criteria":
            store_criteria.add(CRITERIA)
        elif call == "scores":
            store_scores.current([uuid7()])
        elif call == "stale":
            store_scores.stale_or_unscored()
        else:
            store_scores.latest_cached("a" * 16)


def test_an_unreadable_row_is_a_store_error(
    criteria: StoreCriteria, scores: StoreScores, offers: StoreOffers, migrated: Engine
) -> None:
    item = _offer(offers, 1)
    with migrated.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO criteria_versions (id, version, created_at, criteria) "
                "VALUES ('x', 1, 't', '{\"bad\": 1}')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO offer_scores VALUES ('y', 'dddddddddddddddd', 'dddddddddddddddd', "
                f"'{item.id}', 50, 'r', 'not json', '[]', '[]', 'en', 'p', 1, 1, 't', NULL)"
            )
        )

    with pytest.raises(StoreError, match="could not be read back"):
        criteria.current()
    with pytest.raises(StoreError, match="could not be read back"):
        scores.current([item.id])


def test_stale_or_unscored_leaves_out_a_thin_offer_scored_or_not(
    criteria: StoreCriteria, scores: StoreScores, offers: StoreOffers
) -> None:
    def card(number: int) -> Offer:
        fields = (f"Architecte IA {number}", "Thales", "Paris")
        raw = RawOffer(
            source="linkedin",
            native_id=str(4000 + number),
            title=fields[0],
            company=fields[1],
            location=fields[2],
            listing_url=f"https://www.linkedin.com/jobs/view/{4000 + number}",
            snippet=" · ".join(fields),
        )
        return offers.add(raw, hydration="snippet_only", description=None).offer

    criteria.add(CRITERIA)
    full = _offer(offers, 1)
    unscored_card, scored_card = card(2), card(3)
    scores.add(new_score(scored_card.id, score=25))  # a guess on a title, from before QF-2
    criteria.add(Criteria(working_languages=("en",), seniority="lead"))  # every Score is stale

    assert scores.stale_or_unscored() == [full.id]  # quick fix QF-2: no sweep loop on cards
    assert unscored_card.id not in scores.stale_or_unscored()


def test_stale_or_unscored_follows_the_current_versions_in_stored_order(
    criteria: StoreCriteria, scores: StoreScores, offers: StoreOffers, sessions: StoreSessions
) -> None:
    inputs = StoreInputs(sessions)
    inputs.add_version(
        NewInputVersion(**cv_version().model_dump(exclude={"version", "imported_at"}))
    )
    criteria.add(CRITERIA)
    items = [_offer(offers, number) for number in (1, 2, 3, 4, 5)]
    for item in items[1:4]:
        scores.add(new_score(item.id, text=item))  # criteria 1, CV 1: current

    assert scores.stale_or_unscored() == [items[0].id, items[4].id]

    criteria.add(Criteria(working_languages=("en",), seniority="lead"))

    assert scores.stale_or_unscored() == [item.id for item in items]

    for item in items:
        scores.add(new_score(item.id, text=item).model_copy(update={"criteria_version": 2}))
    newer_cv = cv_version().model_copy(update={"source_hash": "f" * 16})
    inputs.add_version(NewInputVersion(**newer_cv.model_dump(exclude={"version", "imported_at"})))

    assert scores.stale_or_unscored() == [item.id for item in items]


def _statements(engine: Engine) -> list[str]:
    """Record every SQL statement the engine runs from now on."""
    seen: list[str] = []

    def record(conn: object, cursor: object, statement: str, *args: object) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return seen


def _loads_descriptions(statements: list[str]) -> bool:
    """Whether a statement selects the description column itself, not only a test on it."""
    return any(
        "offers.description" in statement.split("FROM")[0]
        and "CASE" not in statement.split("FROM")[0]
        for statement in statements
    )


def test_a_hydrated_offer_with_a_guess_from_its_snippet_is_stale(
    criteria: StoreCriteria, scores: StoreScores, offers: StoreOffers, migrated: Engine
) -> None:
    criteria.add(CRITERIA)
    legacy, guessed, real = (_offer(offers, number) for number in (1, 2, 3))
    before = guessed.model_copy(update={"description": None})  # its text before the paste
    scores.add(new_score(legacy.id))  # stored before QF-2: no hash, and the Offer is described
    scores.add(new_score(guessed.id, text=before))
    scores.add(new_score(real.id, text=real))
    seen = _statements(migrated)

    assert scores.stale_or_unscored() == [legacy.id, guessed.id]
    hashed = [s for s in seen if "offers.description" in s.split("FROM")[0] and "IN (" in s]
    assert len(hashed) == 1  # only the described Offers whose Score carries a hash


def test_the_sweep_loads_no_description_when_none_is_needed(
    criteria: StoreCriteria, scores: StoreScores, offers: StoreOffers, migrated: Engine
) -> None:
    criteria.add(CRITERIA)
    _offer(offers, 1)  # described, unscored: unscored is enough
    seen = _statements(migrated)

    assert len(scores.stale_or_unscored()) == 1
    assert not _loads_descriptions(seen)
