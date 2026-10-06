"""Story 9.3: a match decision and the Offer's text, written in one unit of work."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from alembic import command
from sqlalchemy import Engine, text

from propulse.adapters.store import (
    StoreMatchHydrations,
    StoreOffers,
    StorePostingMatches,
    StorePostingReads,
    StoreResolutions,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.applications import StoreApplications
from propulse.adapters.store.migrate import migration_config
from propulse.domain.applications import ApplicationStatus
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.posting_match import Decision, MatchReason, NewMatchDecision
from propulse.domain.postings import read_ok
from propulse.domain.resolution import Candidate, NewResolutionAttempt, ResolutionStatus
from propulse.ports.errors import MatchKeptSubmitted

AT = datetime(2026, 10, 5, 7, 0, tzinfo=UTC)
URL = "https://careers.thalesgroup.com/fr/fr/job/1/a"
KEY = "a" * 16
TEXT = "PROPULSE-ATOMIC-5e1b: the posting's text."
CONFIRMED = Decision.CONFIRMED


@pytest.fixture
def migrated(make_engine: Callable[..., Engine]) -> Engine:
    engine = make_engine()
    run_migrations(engine)
    return engine


@pytest.fixture
def sessions(migrated: Engine) -> StoreSessions:
    return StoreSessions(migrated)


@pytest.fixture
def offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="snippet",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


def _clear(offer: Offer) -> NewMatchDecision:
    return NewMatchDecision(
        offer.id, URL, 1, KEY, CONFIRMED, "system", reason=MatchReason.CLEAR_MATCH
    )


def _override(offer: Offer) -> NewMatchDecision:
    return NewMatchDecision(
        offer.id, URL, 1, KEY, Decision.REJECTED, "bruno", reason=MatchReason.OVERRIDES_CLEAR_MATCH
    )


def _transitions(migrated: Engine) -> list[tuple[str, str, str]]:
    with migrated.connect() as connection:
        rows = connection.execute(
            text("SELECT action, from_status, to_status FROM application_transitions")
        )
        return [tuple(row) for row in rows]  # type: ignore[misc]


def test_a_confirmation_stores_the_text_the_application_and_the_decision(
    sessions: StoreSessions, offer: Offer
) -> None:
    outcome = StoreMatchHydrations(sessions, clock=lambda: AT).confirm(
        _clear(offer), description=TEXT, apply_url=f"{URL}/apply"
    )

    assert outcome is not None
    assert (outcome.previous, outcome.application_created) == ("snippet_only", True)
    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert (stored.hydration, stored.description) == ("driven", TEXT)
    [decision] = StorePostingMatches(sessions).for_offer(offer.id)
    assert (decision.actor, decision.reason) == ("system", MatchReason.CLEAR_MATCH)


def test_a_confirmation_after_a_paste_writes_nothing(sessions: StoreSessions, offer: Offer) -> None:
    StoreOffers(sessions).hydrate(
        offer.id, description="Pasted.", apply_url=None, hydration="pasted"
    )

    outcome = StoreMatchHydrations(sessions).confirm(_clear(offer), description=TEXT, apply_url=URL)

    assert outcome is None
    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert (stored.hydration, stored.description) == ("pasted", "Pasted.")
    assert StorePostingMatches(sessions).for_offer(offer.id) == ()


def test_a_failing_decision_leaves_the_offer_untouched(
    sessions: StoreSessions, offer: Offer, migrated: Engine
) -> None:
    with migrated.begin() as connection:  # a decision row that cannot be inserted
        connection.execute(
            text(
                "CREATE TRIGGER refuse BEFORE INSERT ON posting_match_decisions "
                "BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )

    with pytest.raises(Exception, match="refused|failed"):
        StoreMatchHydrations(sessions).confirm(_clear(offer), description=TEXT, apply_url=URL)

    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert stored.hydration == "snippet_only"
    assert StoreApplications(sessions).for_offer(offer.id) is None


def test_a_revert_takes_the_text_back_and_records_the_application_s_move(
    sessions: StoreSessions, offer: Offer, migrated: Engine
) -> None:
    hydrations = StoreMatchHydrations(sessions, clock=lambda: AT)
    hydrations.confirm(_clear(offer), description=TEXT, apply_url=URL)

    reverted = hydrations.revert(_override(offer), description=TEXT)

    assert reverted is not None
    assert (reverted.offer.hydration, reverted.offer.description, reverted.offer.apply_url) == (
        "snippet_only",
        None,
        None,
    )
    assert reverted.application_status is ApplicationStatus.IDENTIFIED
    reasons = [d.reason for d in StorePostingMatches(sessions).for_offer(offer.id)]
    assert reasons == [MatchReason.CLEAR_MATCH, MatchReason.OVERRIDES_CLEAR_MATCH]
    assert _transitions(migrated) == [("posting_rejected", "identified", "identified")]


def test_a_revert_of_another_text_writes_nothing(sessions: StoreSessions, offer: Offer) -> None:
    hydrations = StoreMatchHydrations(sessions)
    hydrations.confirm(_clear(offer), description=TEXT, apply_url=URL)

    assert hydrations.revert(_override(offer), description="Another text.") is None
    assert len(StorePostingMatches(sessions).for_offer(offer.id)) == 1


def test_a_submitted_application_refuses_the_revert(
    sessions: StoreSessions, offer: Offer, migrated: Engine
) -> None:
    hydrations = StoreMatchHydrations(sessions)
    hydrations.confirm(_clear(offer), description=TEXT, apply_url=URL)
    with migrated.begin() as connection:
        connection.execute(text("UPDATE applications SET status = 'submitted_manually'"))

    with pytest.raises(MatchKeptSubmitted):
        hydrations.revert(_override(offer), description=TEXT)

    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert stored.hydration == "driven"
    assert _transitions(migrated) == []


def test_a_read_keeps_its_publication_day_and_an_attempt_is_found_by_its_run_key(
    sessions: StoreSessions, offer: Offer
) -> None:
    StoreResolutions(sessions).add_attempt(
        NewResolutionAttempt(
            offer.id, KEY, "0" * 16, "Thales", ResolutionStatus.CANDIDATES_FOUND, None, 1
        ),
        (Candidate(1, "Architecte IA", "Paris", URL, 1000),),
    )
    stored = StorePostingReads(sessions).add(
        offer.id, KEY, 1, read_ok(URL, TEXT, URL, "2026-09-30T08:00:00Z")
    )

    assert stored.read.published == "2026-09-30"
    attempts = StoreResolutions(sessions).by_run_keys([KEY, "b" * 16])
    assert list(attempts) == [KEY]
    assert attempts[KEY].candidates[0].url == URL


def test_the_0037_downgrade_refuses_while_a_posting_was_rejected(
    sessions: StoreSessions, offer: Offer, migrated: Engine
) -> None:
    hydrations = StoreMatchHydrations(sessions)
    hydrations.confirm(_clear(offer), description=TEXT, apply_url=URL)
    hydrations.revert(_override(offer), description=TEXT)

    with pytest.raises(RuntimeError, match="refusing to drop"), migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0036")

    assert _transitions(migrated) == [("posting_rejected", "identified", "identified")]


def test_the_0037_downgrade_rebuilds_the_transitions_and_upgrades_again(
    migrated: Engine,
) -> None:
    with migrated.begin() as connection:
        command.downgrade(migration_config(connection), "0036")
    with migrated.connect() as connection:
        sql = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE name = 'application_transitions'")
        ).scalar_one()
        triggers = connection.execute(
            text(
                "SELECT count(*) FROM sqlite_master WHERE type = 'trigger' AND "
                "tbl_name = 'application_transitions'"
            )
        ).scalar_one()
    assert "posting_rejected" not in sql
    assert triggers == 3

    assert run_migrations(migrated) == ("0036", "0038")
