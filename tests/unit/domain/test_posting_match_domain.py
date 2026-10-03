"""Story 8.4b: the current proposal, derived from the attempt, the decisions and the reads."""

from uuid import UUID

import pytest

from propulse.domain.offers import Hydration, Offer
from propulse.domain.posting_match import (
    Decision,
    NewMatchDecision,
    current_proposal,
    decision_for,
    next_undecided,
    reject_run_key,
)
from propulse.domain.postings import (
    StoredPostingRead,
    read_ok,
    read_unparseable,
    read_unreachable,
)
from propulse.domain.resolution import Candidate, ResolutionAttempt, ResolutionStatus

OFFER_ID = UUID("01920000-0000-7000-8000-0000000000aa")
OTHER_ID = UUID("01920000-0000-7000-8000-0000000000bb")
KEY = "a" * 16
LATER = "b" * 16
URLS = tuple(f"https://careers.thalesgroup.com/fr/fr/job/R{rank}/Architecte" for rank in (1, 2, 3))
AT = "2026-10-02T06:00:00.000Z"


def _offer(hydration: Hydration = "snippet_only") -> Offer:
    return Offer(
        id=OFFER_ID,
        display_no=7,
        source="linkedin",
        native_id="7",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/7",
        snippet="text",
        fingerprint="0" * 16,
        hydration=hydration,
        first_seen_at=AT,
    )


def _attempt(run_key: str = KEY, urls: tuple[str, ...] = URLS) -> ResolutionAttempt:
    return ResolutionAttempt(
        offer_id=OFFER_ID,
        run_key=run_key,
        input_hash="0" * 16,
        employer="Thales",
        status=ResolutionStatus.CANDIDATES_FOUND,
        cause=None,
        postings_seen=10,
        created_at=AT,
        candidates=tuple(
            Candidate(rank, f"Architecte IA {rank}", "Paris" if rank == 1 else None, url, 900)
            for rank, url in enumerate(urls, start=1)
        ),
    )


def _ok(rank: int, run_key: str = KEY, offer_id: UUID = OFFER_ID) -> StoredPostingRead:
    url = URLS[rank - 1]
    return StoredPostingRead(offer_id, run_key, rank, read_ok(url, "Texte.", f"{url}/apply"), AT)


def _decided(rank: int, decision: Decision, run_key: str = KEY) -> NewMatchDecision:
    attempt = _attempt(run_key)
    actor = "system" if decision is Decision.UNREADABLE else "bruno"
    return decision_for(OFFER_ID, attempt, attempt.candidates[rank - 1], decision, actor)


def test_an_ok_read_of_the_top_candidate_is_the_proposal() -> None:
    read = _ok(1)

    proposal = current_proposal(_offer(), _attempt(), (), {1: read})

    assert proposal is not None
    view = proposal.view()
    assert (view.read_id, view.host, view.title, view.location, view.rank) == (
        read.id,
        "careers.thalesgroup.com",
        "Architecte IA 1",
        "Paris",
        1,
    )


@pytest.mark.parametrize(
    "read",
    [
        StoredPostingRead(OFFER_ID, KEY, 1, read_unreachable(URLS[0], "network_error"), AT),
        StoredPostingRead(OFFER_ID, KEY, 1, read_unparseable(URLS[0], "no_job_posting"), AT),
    ],
)
def test_a_top_read_that_failed_overnight_proposes_nothing(read: StoredPostingRead) -> None:
    assert current_proposal(_offer(), _attempt(), (), {1: read}) is None


def test_without_a_read_or_an_attempt_nothing_is_proposed() -> None:
    assert current_proposal(_offer(), _attempt(), (), {}) is None
    assert current_proposal(_offer(), None, (), {1: _ok(1)}) is None


@pytest.mark.parametrize("hydration", ["pasted", "driven"])
def test_a_hydrated_offer_has_no_proposal(hydration: Hydration) -> None:
    assert current_proposal(_offer(hydration), _attempt(), (), {1: _ok(1)}) is None


def test_a_read_of_another_attempt_rank_or_offer_is_ignored() -> None:
    assert current_proposal(_offer(), _attempt(), (), {1: _ok(1, run_key=LATER)}) is None
    assert current_proposal(_offer(), _attempt(), (), {1: _ok(2)}) is None
    assert current_proposal(_offer(), _attempt(), (), {1: _ok(1, offer_id=OTHER_ID)}) is None


def test_a_rejected_top_candidate_hands_over_to_the_next_read_one() -> None:
    decisions = (_decided(1, Decision.REJECTED),)

    proposal = current_proposal(_offer(), _attempt(), decisions, {1: _ok(1), 2: _ok(2)})

    assert proposal is not None
    assert proposal.candidate.rank == 2


def test_the_next_candidate_without_a_read_proposes_nothing_yet() -> None:
    decisions = (_decided(1, Decision.REJECTED),)

    assert current_proposal(_offer(), _attempt(), decisions, {1: _ok(1), 3: _ok(3)}) is None


def test_an_unreadable_rank_two_is_skipped_for_rank_three() -> None:
    decisions = (_decided(1, Decision.REJECTED), _decided(2, Decision.UNREADABLE))

    proposal = current_proposal(_offer(), _attempt(), decisions, {3: _ok(3)})

    assert proposal is not None
    assert proposal.candidate.rank == 3


def test_when_every_candidate_is_decided_nothing_is_left() -> None:
    decisions = tuple(_decided(rank, Decision.REJECTED) for rank in (1, 2, 3))

    assert next_undecided(_attempt(), decisions) is None
    assert current_proposal(_offer(), _attempt(), decisions, {3: _ok(3)}) is None


def test_a_rejected_url_reappearing_in_a_later_attempt_is_skipped() -> None:
    rejected = (_decided(1, Decision.REJECTED),)  # URLS[0], in the attempt KEY
    later = _attempt(LATER, (URLS[0], URLS[1]))

    proposal = current_proposal(_offer(), later, rejected, {2: _ok(2, run_key=LATER)})

    assert proposal is not None
    assert (proposal.candidate.rank, proposal.candidate.url) == (2, URLS[1])


def test_a_confirmed_url_in_a_later_attempt_is_not_barred() -> None:
    confirmed = (_decided(1, Decision.CONFIRMED),)
    later = _attempt(LATER)

    assert next_undecided(later, confirmed) == later.candidates[0]


def test_the_reject_run_key_is_sixteen_hex_characters_and_unique_per_read() -> None:
    first = reject_run_key(KEY, OFFER_ID)

    assert len(first) == 16
    assert all(char in "0123456789abcdef" for char in first)
    assert first != reject_run_key(KEY, OTHER_ID)
