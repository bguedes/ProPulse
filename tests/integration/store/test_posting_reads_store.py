"""The posting reads store (story 8.4a): append-only rows, and the sweep's read-due Offers."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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
    StoreScores,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.append_only import (
    POSTING_READS_DELETE_REJECTED,
    POSTING_READS_REPLACE_REJECTED,
    POSTING_READS_UPDATE_REJECTED,
)
from propulse.adapters.store.migrate import migration_config
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.posting_match import Decision, NewMatchDecision
from propulse.domain.postings import PostingRead, ReadStatus, read_ok, read_unreachable
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionStatus,
    resolution_input_hash,
    resolution_run_key,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import PostingReadsAppendOnlyViolation, StoreError, StoreUnavailable
from tests.fixtures.scoring import new_score

AT = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)
URL = "https://careers.thalesgroup.com/fr/fr/job/1/a"
APPLY = f"{URL}/apply"
OK = read_ok(URL, "Une description.", APPLY)
CANDIDATES = (Candidate(1, "Architecte IA", None, URL, 1000),)
THRESHOLD = 70


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def postings(sessions: StoreSessions) -> StorePostingReads:
    return StorePostingReads(sessions, clock=lambda: AT)


@pytest.fixture
def resolutions(sessions: StoreSessions) -> StoreResolutions:
    return StoreResolutions(sessions, clock=lambda: AT)


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="snippet",
    )
    stored = StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer
    StoreScores(sessions).add(new_score(stored.id, score=85))
    return stored


def _key(offer: Offer) -> str:
    return resolution_run_key(offer)


def _resolve(
    resolutions: StoreResolutions,
    offer: Offer,
    status: ResolutionStatus = ResolutionStatus.CANDIDATES_FOUND,
) -> str:
    candidates = CANDIDATES if status is ResolutionStatus.CANDIDATES_FOUND else ()
    attempt = NewResolutionAttempt(
        offer_id=offer.id,
        run_key=_key(offer),
        input_hash=resolution_input_hash(offer),
        employer="Thales",
        status=status,
        cause=None,
        postings_seen=1,
    )
    return resolutions.add_attempt(attempt, candidates).run_key


def test_a_read_round_trips(postings: StorePostingReads, offer: Offer) -> None:
    stored = postings.add(offer.id, _key(offer), 1, OK)

    assert (stored.offer_id, stored.run_key, stored.rank, stored.read) == (
        offer.id,
        _key(offer),
        1,
        OK,
    )
    assert stored.read_at == "2026-10-02T06:00:00.000Z"
    assert postings.latest_for(offer.id, _key(offer), 1) == stored
    assert postings.latest_ok_for(offer.id, _key(offer), 1) == stored


def test_the_description_length_is_stored(
    postings: StorePostingReads, offer: Offer, migrated: Engine
) -> None:
    postings.add(offer.id, _key(offer), 1, OK)

    with migrated.connect() as connection:
        length = connection.execute(text("SELECT description_length FROM posting_reads"))
        assert length.scalar_one() == len("Une description.")


def test_the_latest_ok_read_ignores_later_failures(
    postings: StorePostingReads, offer: Offer
) -> None:
    ok = postings.add(offer.id, _key(offer), 1, OK)
    failed = postings.add(offer.id, _key(offer), 1, read_unreachable(URL, "network_error"))

    assert postings.latest_ok_for(offer.id, _key(offer), 1) == ok
    assert postings.latest_for(offer.id, _key(offer), 1) == failed


def test_reads_are_kept_apart_by_attempt_and_rank(
    postings: StorePostingReads, offer: Offer
) -> None:
    postings.add(offer.id, _key(offer), 1, OK)

    assert postings.latest_for(offer.id, "f" * 16, 1) is None
    assert postings.latest_for(offer.id, _key(offer), 2) is None


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("UPDATE posting_reads SET status = 'unreachable'", POSTING_READS_UPDATE_REJECTED),
        ("DELETE FROM posting_reads", POSTING_READS_DELETE_REJECTED),
        (
            "INSERT OR REPLACE INTO posting_reads SELECT * FROM posting_reads",
            POSTING_READS_REPLACE_REJECTED,
        ),
    ],
)
def test_the_store_refuses_to_change_a_read(
    postings: StorePostingReads, offer: Offer, migrated: Engine, statement: str, expected: str
) -> None:
    stored = postings.add(offer.id, _key(offer), 1, OK)

    with pytest.raises(PostingReadsAppendOnlyViolation) as raised, migrated.begin() as connection:
        connection.execute(text(statement))

    assert str(raised.value) == expected
    assert postings.latest_for(offer.id, _key(offer), 1) == stored


@pytest.mark.parametrize(
    ("columns", "constraint"),
    [
        ("'fetched', 'x', 'https://a', 1", "ck_posting_reads_status"),
        ("'ok', NULL, 'https://a', 0", "ck_posting_reads_ok_has_text"),
        ("'unreachable', 'x', 'https://a', 1", "ck_posting_reads_ok_has_text"),
        ("'ok', 'x', 'https://a', 100001", "ck_posting_reads_description_length"),
    ],
)
def test_the_schema_holds_its_constraints(
    postings: StorePostingReads, offer: Offer, migrated: Engine, columns: str, constraint: str
) -> None:
    postings.add(offer.id, _key(offer), 1, OK)
    status, description, apply_url, length = (part.strip() for part in columns.split(","))
    statement = (
        f"INSERT INTO posting_reads SELECT 'y', offer_id, run_key, rank, url, {status}, cause, "  # noqa: S608 - test literals
        f"{description}, {apply_url}, {length}, read_at, published_on FROM posting_reads"
    )

    with pytest.raises(IntegrityError, match=constraint), migrated.begin() as connection:
        connection.execute(text(statement))


def test_a_rank_past_three_is_refused(
    postings: StorePostingReads, offer: Offer, migrated: Engine
) -> None:
    postings.add(offer.id, _key(offer), 1, OK)

    with pytest.raises(IntegrityError, match="ck_posting_reads_rank"), migrated.begin() as c:
        c.execute(
            text(
                "INSERT INTO posting_reads SELECT 'y', offer_id, run_key, 4, url, status, "
                "cause, description, apply_url, description_length, read_at, published_on "
                "FROM posting_reads"
            )
        )


@pytest.mark.parametrize("call", ["add", "latest", "latest_ok"])
def test_an_unusable_store_is_unavailable(
    make_engine: Callable[..., Engine], offer: Offer, tmp_path: Path, call: str
) -> None:
    fresh = StorePostingReads(StoreSessions(make_engine(tmp_path / "fresh.db")))
    with pytest.raises(StoreUnavailable):
        if call == "add":
            fresh.add(offer.id, "0" * 16, 1, OK)
        elif call == "latest":
            fresh.latest_for(offer.id, "0" * 16, 1)
        else:
            fresh.latest_ok_for(offer.id, "0" * 16, 1)


def test_an_unreadable_row_is_a_store_error(
    postings: StorePostingReads, offer: Offer, migrated: Engine
) -> None:
    postings.add(offer.id, _key(offer), 1, OK)
    with migrated.begin() as connection:
        connection.execute(text("DROP TRIGGER posting_reads_no_update"))
        connection.execute(text("PRAGMA ignore_check_constraints = 1"))
        connection.execute(text("UPDATE posting_reads SET status = 'fetched'"))
        connection.execute(text("PRAGMA ignore_check_constraints = 0"))

    with pytest.raises(StoreError, match="could not be read back"):
        postings.latest_for(offer.id, _key(offer), 1)


def test_the_0024_downgrade_refuses_while_a_read_is_stored(
    postings: StorePostingReads, offer: Offer, migrated: Engine
) -> None:
    postings.add(offer.id, _key(offer), 1, OK)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0023")

    assert "posting_reads" in inspect(migrated).get_table_names()


def test_the_0024_downgrade_drops_the_empty_table_and_upgrades_again(migrated: Engine) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0023")

    assert "posting_reads" not in inspect(migrated).get_table_names()
    assert run_migrations(migrated) == ("0023", "0038")
    assert "posting_reads" in inspect(migrated).get_table_names()


# ---------------------------------------------------------------------------- the sweep (due)

BEFORE = format_timestamp(AT + timedelta(hours=6))
"""A retry cutoff after every row's timestamp: anything unreachable is old enough."""
TOO_SOON = format_timestamp(AT - timedelta(seconds=1))


def test_found_candidates_without_a_read_are_due(
    resolutions: StoreResolutions, offer: Offer
) -> None:
    _resolve(resolutions, offer)

    assert resolutions.due(THRESHOLD, BEFORE) == [offer.id]


def test_an_ok_read_takes_the_offer_out_of_the_sweep(
    resolutions: StoreResolutions, postings: StorePostingReads, offer: Offer
) -> None:
    key = _resolve(resolutions, offer)
    postings.add(offer.id, key, 1, OK)
    postings.add(offer.id, key, 1, read_unreachable(URL, "network_error"))  # an ok one exists

    assert resolutions.due(THRESHOLD, BEFORE) == []


def test_an_unreachable_read_is_due_once_old_enough(
    resolutions: StoreResolutions, postings: StorePostingReads, offer: Offer
) -> None:
    key = _resolve(resolutions, offer)
    postings.add(offer.id, key, 1, read_unreachable(URL, "network_error"))

    assert resolutions.due(THRESHOLD, TOO_SOON) == []
    assert resolutions.due(THRESHOLD, BEFORE) == [offer.id]


@pytest.mark.parametrize(
    "read",
    [
        PostingRead(URL, ReadStatus.UNPARSEABLE, cause="no_job_posting"),
        PostingRead(URL, ReadStatus.EMPTY_DESCRIPTION),
    ],
)
def test_an_unparseable_or_empty_read_is_never_due(
    resolutions: StoreResolutions, postings: StorePostingReads, offer: Offer, read: PostingRead
) -> None:
    key = _resolve(resolutions, offer)
    postings.add(offer.id, key, 1, read)

    assert resolutions.due(THRESHOLD, BEFORE) == []


def test_a_read_of_another_rank_or_attempt_does_not_count(
    resolutions: StoreResolutions, postings: StorePostingReads, offer: Offer
) -> None:
    key = _resolve(resolutions, offer)
    postings.add(offer.id, key, 2, OK)
    postings.add(offer.id, "f" * 16, 1, OK)

    assert resolutions.due(THRESHOLD, BEFORE) == [offer.id]


def test_a_not_found_attempt_is_never_due(resolutions: StoreResolutions, offer: Offer) -> None:
    _resolve(resolutions, offer, ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE)

    assert resolutions.due(THRESHOLD, BEFORE) == []


def test_a_retry_keyed_attempt_leaves_the_sweep_once_its_read_is_ok(
    resolutions: StoreResolutions, postings: StorePostingReads, offer: Offer
) -> None:
    _resolve(resolutions, offer, ResolutionStatus.EMPLOYER_UNREACHABLE)
    retry_key = "abcdef0123456789"
    resolutions.add_attempt(
        NewResolutionAttempt(
            offer_id=offer.id,
            run_key=retry_key,
            input_hash=resolution_input_hash(offer),
            employer="Thales",
            status=ResolutionStatus.CANDIDATES_FOUND,
            cause=None,
            postings_seen=1,
        ),
        CANDIDATES,
    )
    postings.add(offer.id, retry_key, 1, read_unreachable(URL, "network_error"))
    assert resolutions.due(THRESHOLD, BEFORE) == [offer.id]

    postings.add(offer.id, retry_key, 1, OK)

    assert resolutions.due(THRESHOLD, BEFORE) == []


# ----------------------------------- story 8.4b: the sweep targets the first undecided candidate

SECOND = "https://careers.thalesgroup.com/fr/fr/job/2/b"


def _resolve_two(resolutions: StoreResolutions, offer: Offer, run_key: str) -> str:
    attempt = NewResolutionAttempt(
        offer_id=offer.id,
        run_key=run_key,
        input_hash=resolution_input_hash(offer),
        employer="Thales",
        status=ResolutionStatus.CANDIDATES_FOUND,
        cause=None,
        postings_seen=2,
    )
    candidates = (*CANDIDATES, Candidate(2, "Architecte IA senior", None, SECOND, 700))
    return resolutions.add_attempt(attempt, candidates).run_key


def test_an_unreachable_rank_two_left_by_a_rejection_is_due_once_old_enough(
    resolutions: StoreResolutions,
    postings: StorePostingReads,
    offer: Offer,
    sessions: StoreSessions,
) -> None:
    key = _resolve_two(resolutions, offer, _key(offer))
    postings.add(offer.id, key, 1, OK)
    StorePostingMatches(sessions).add(
        NewMatchDecision(offer.id, URL, 1, key, Decision.REJECTED, "bruno")
    )
    postings.add(offer.id, key, 2, read_unreachable(SECOND, "network_error"))

    assert resolutions.due(THRESHOLD, TOO_SOON) == []
    assert resolutions.due(THRESHOLD, BEFORE) == [offer.id]

    postings.add(offer.id, key, 2, read_ok(SECOND, "Deux.", f"{SECOND}/apply"))

    assert resolutions.due(THRESHOLD, BEFORE) == []


def test_a_new_attempt_whose_rejected_top_url_is_back_is_due_for_rank_two(
    resolutions: StoreResolutions,
    postings: StorePostingReads,
    offer: Offer,
    sessions: StoreSessions,
) -> None:
    StorePostingMatches(sessions).add(
        NewMatchDecision(offer.id, URL, 1, "f" * 16, Decision.REJECTED, "bruno")
    )
    key = _resolve_two(resolutions, offer, _key(offer))
    postings.add(offer.id, key, 1, OK)  # rank 1 read, but its URL is barred

    assert resolutions.due(THRESHOLD, BEFORE) == [offer.id]

    postings.add(offer.id, key, 2, read_ok(SECOND, "Deux.", f"{SECOND}/apply"))

    assert resolutions.due(THRESHOLD, BEFORE) == []


def test_every_candidate_decided_is_never_due(
    resolutions: StoreResolutions, offer: Offer, sessions: StoreSessions
) -> None:
    key = _resolve(resolutions, offer)
    StorePostingMatches(sessions).add(
        NewMatchDecision(offer.id, URL, 1, key, Decision.UNREADABLE, "system")
    )

    assert resolutions.due(THRESHOLD, BEFORE) == []
