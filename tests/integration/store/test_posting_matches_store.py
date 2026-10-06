"""The match decisions store (story 8.4b), and the batched reads the list derives from."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError

from propulse.adapters.store import (
    StoreOffers,
    StorePostingMatches,
    StorePostingReads,
    StoreResolutions,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    MATCH_DECISIONS_DELETE_REJECTED,
    MATCH_DECISIONS_REPLACE_REJECTED,
    MATCH_DECISIONS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.posting_match import REASON_OF, Decision, MatchReason, NewMatchDecision
from propulse.domain.postings import read_ok, read_unreachable
from propulse.domain.resolution import Candidate, NewResolutionAttempt, ResolutionStatus
from propulse.ports.errors import (
    PostingMatchDecisionsAppendOnlyViolation,
    StoreError,
    StoreUnavailable,
)

AT = datetime(2026, 10, 3, 7, 0, tzinfo=UTC)
URL = "https://careers.thalesgroup.com/fr/fr/job/1/a"
KEY = "a" * 16


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def decisions(sessions: StoreSessions) -> StorePostingMatches:
    return StorePostingMatches(sessions, clock=lambda: AT)


def _offer(sessions: StoreSessions, native_id: str) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=native_id,
        title=f"Architecte IA {native_id}",
        company="Thales",
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}",
        snippet="snippet",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    return _offer(sessions, "4242")


def _decision(
    offer: Offer, decision: Decision = Decision.REJECTED, rank: int = 1
) -> NewMatchDecision:
    actor = "system" if decision is Decision.UNREADABLE else "bruno"
    return NewMatchDecision(offer.id, URL, rank, KEY, decision, actor)


def test_a_decision_round_trips(decisions: StorePostingMatches, offer: Offer) -> None:
    stored = decisions.add(_decision(offer))

    assert (stored.offer_id, stored.url, stored.rank, stored.run_key) == (offer.id, URL, 1, KEY)
    assert (stored.decision, stored.actor) == (Decision.REJECTED, "bruno")
    assert stored.decided_at == "2026-10-03T07:00:00.000Z"
    assert decisions.for_offer(offer.id) == (stored,)


def test_decisions_come_back_oldest_first_by_offer(
    decisions: StorePostingMatches, offer: Offer, sessions: StoreSessions
) -> None:
    other = _offer(sessions, "4343")
    first = decisions.add(_decision(offer))
    second = decisions.add(_decision(offer, Decision.UNREADABLE, rank=2))
    theirs = decisions.add(_decision(other, Decision.CONFIRMED))

    assert decisions.for_offer(offer.id) == (first, second)
    assert decisions.for_offers((offer.id, other.id)) == {
        offer.id: (first, second),
        other.id: (theirs,),
    }
    assert decisions.for_offers(()) == {}


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (
            "UPDATE posting_match_decisions SET decision = 'confirmed'",
            MATCH_DECISIONS_UPDATE_REJECTED,
        ),
        ("DELETE FROM posting_match_decisions", MATCH_DECISIONS_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO posting_match_decisions SELECT * FROM posting_match_decisions",
            MATCH_DECISIONS_REPLACE_REJECTED,
        ),
    ],
)
def test_the_store_refuses_to_change_a_decision(
    decisions: StorePostingMatches, offer: Offer, migrated: Engine, statement: str, expected: str
) -> None:
    stored = decisions.add(_decision(offer))

    with pytest.raises(PostingMatchDecisionsAppendOnlyViolation) as raised, migrated.begin() as c:
        c.execute(text(statement))

    assert str(raised.value) == expected
    assert decisions.for_offer(offer.id) == (stored,)


@pytest.mark.parametrize(
    ("rank", "decision", "actor", "reason", "constraint"),
    [
        ("4", "'rejected'", "'bruno'", "NULL", "ck_posting_match_decisions_rank"),
        ("1", "'fetched'", "'bruno'", "NULL", "ck_posting_match_decisions_decision"),
        ("1", "'rejected'", "'someone'", "NULL", "ck_posting_match_decisions_actor"),
        ("1", "'confirmed'", "'system'", "'obvious'", "ck_posting_match_decisions_reason"),
        ("1", "'confirmed'", "'bruno'", "'clear_match'", "ck_posting_match_decisions_reason"),
        ("1", "'rejected'", "'system'", "'clear_match'", "ck_posting_match_decisions_reason"),
        (
            "1",
            "'rejected'",
            "'system'",
            "'overrides_clear_match'",
            "ck_posting_match_decisions_reason",
        ),
        (
            "1",
            "'confirmed'",
            "'bruno'",
            "'overrides_clear_match'",
            "ck_posting_match_decisions_reason",
        ),
    ],
)
def test_the_schema_holds_its_constraints(  # noqa: PLR0913 - one value per column
    decisions: StorePostingMatches,
    offer: Offer,
    migrated: Engine,
    rank: str,
    decision: str,
    actor: str,
    reason: str,
    constraint: str,
) -> None:
    decisions.add(_decision(offer))
    statement = (
        f"INSERT INTO posting_match_decisions SELECT 'y', offer_id, url, {rank}, run_key, "  # noqa: S608 - test literals
        f"{decision}, {actor}, decided_at, {reason} FROM posting_match_decisions"
    )

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(text(statement))


@pytest.mark.parametrize("call", ["add", "for_offer"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = StorePostingMatches(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(_decision(offer))
        else:
            fresh.for_offer(offer.id)


def test_an_unreadable_row_is_a_store_error(
    decisions: StorePostingMatches, offer: Offer, migrated: Engine
) -> None:
    decisions.add(_decision(offer))
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER posting_match_decisions_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE posting_match_decisions SET actor = 'someone'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        decisions.for_offer(offer.id)


@pytest.mark.parametrize("reason", list(MatchReason))
def test_a_decision_keeps_its_reason(
    decisions: StorePostingMatches, offer: Offer, reason: MatchReason
) -> None:
    decision, actor = REASON_OF[reason]
    stored = decisions.add(NewMatchDecision(offer.id, URL, 1, KEY, decision, actor, reason=reason))

    assert stored.reason is reason
    assert decisions.for_offer(offer.id) == (stored,)


def test_a_decision_without_a_reason_reads_back_none(
    decisions: StorePostingMatches, offer: Offer
) -> None:
    assert decisions.add(_decision(offer)).reason is None


def test_the_0037_downgrade_refuses_while_a_decision_has_a_reason(
    decisions: StorePostingMatches, offer: Offer, migrated: Engine
) -> None:
    decisions.add(
        NewMatchDecision(
            offer.id, URL, 1, KEY, Decision.CONFIRMED, "system", reason=MatchReason.CLEAR_MATCH
        )
    )

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0036")

    columns = {c["name"] for c in inspect(migrated).get_columns("posting_match_decisions")}
    assert "reason" in columns


def test_the_0037_downgrade_drops_the_reason_of_plain_decisions_only(
    decisions: StorePostingMatches, offer: Offer, migrated: Engine
) -> None:
    stored = decisions.add(_decision(offer))

    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0036")

    columns = {c["name"] for c in inspect(migrated).get_columns("posting_match_decisions")}
    assert "reason" not in columns
    assert run_migrations(migrated) == ("0036", "0038")
    assert decisions.for_offer(offer.id) == (stored,)


def test_the_0025_downgrade_refuses_while_a_decision_is_stored(
    decisions: StorePostingMatches, offer: Offer, migrated: Engine
) -> None:
    decisions.add(_decision(offer))

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0024")

    assert "posting_match_decisions" in inspect(migrated).get_table_names()


def test_the_0025_downgrade_drops_the_empty_table_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0024")

    assert "posting_match_decisions" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0024", "0038")


# ------------------------------------------------- the batched reads (posting reads, attempts)


def test_the_batched_reads_answer_the_ok_reads_and_the_latest_attempts(
    sessions: StoreSessions, offer: Offer
) -> None:
    other = _offer(sessions, "4343")
    resolutions = StoreResolutions(sessions, clock=lambda: AT)
    reads = StorePostingReads(sessions, clock=lambda: AT)
    candidates = (Candidate(1, "Architecte IA", None, URL, 900),)
    for key in (KEY, "b" * 16):
        resolutions.add_attempt(
            NewResolutionAttempt(
                offer.id, key, "0" * 16, "Thales", ResolutionStatus.CANDIDATES_FOUND, None, 1
            ),
            candidates,
        )
    ok = reads.add(offer.id, KEY, 1, read_ok(URL, "Texte.", f"{URL}/apply"))
    reads.add(offer.id, KEY, 1, read_unreachable(URL, "network_error"))

    latest = resolutions.latest_for_offers((offer.id, other.id))

    assert set(latest) == {offer.id}
    assert latest[offer.id].run_key == "b" * 16
    assert latest[offer.id].candidates == candidates
    assert reads.ok_for_offers((offer.id, other.id)) == [ok]
