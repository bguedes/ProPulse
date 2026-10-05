"""Story 8.4b: confirming the found posting, rejecting it, and the walk to the next candidate."""

from collections.abc import Iterator
from contextlib import AbstractContextManager
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.posting_match import Decision
from propulse.domain.postings import StoredPostingRead, read_ok, read_unreachable
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionAttempt,
    ResolutionStatus,
)
from propulse.pipeline.manual_offer import HYDRATED_EVENT, ManualOfferService
from propulse.pipeline.posting_match import DECIDED_EVENT, WALK_FAILED_EVENT, PostingMatches
from propulse.pipeline.resolution import POSTING_READ_EVENT, ResolveStage
from propulse.ports.careers import CareersRun
from propulse.ports.errors import (
    OfferAlreadyHydrated,
    OfferNotFound,
    PostingMatchChanged,
    StoreUnavailable,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import (
    REGISTRY,
    THALES_APPLY,
    THALES_DESCRIPTION,
    THALES_PAGE,
    FakeFetcher,
    MemoryPostingMatches,
    MemoryPostingReads,
    MemoryResolutions,
)
from tests.unit.adapters.careers.readers import FakeRun

BASE = "https://careers.thalesgroup.com/fr/fr/job"
URL_1, URL_2, URL_3 = (f"{BASE}/R{rank}/Architecte-IA" for rank in (1, 2, 3))
KEY = "a" * 16
LATER = "b" * 16
TOP_TEXT = "PROPULSE-MATCH-8b41: the posting read overnight."
TOP_APPLY = f"{URL_1}/apply"
NO_JSON_LD = b"<html><body>no structured posting here</body></html>"
"""A page that answers but holds no ``JobPosting``: read ``unparseable``."""


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The service over memory stores, a digest Thales Offer and a scripted careers run."""

    def __init__(self, *, company: str = "Thales") -> None:
        self.offers = MemoryOffers()
        self.offer = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id="4242",
                title="Architecte IA H/F",
                company=company,
                location="Paris",
                listing_url="https://www.linkedin.com/jobs/view/4242",
                snippet="We are hiring.",
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        self.manual = ManualOfferService(self.offers)
        self.resolutions = MemoryResolutions()
        self.reads = MemoryPostingReads()
        self.decisions = MemoryPostingMatches()
        self.run = FakeRun(pages={URL_2: THALES_PAGE, URL_3: THALES_PAGE})
        self.fetcher = FakeFetcher(self.run)
        stage = ResolveStage(
            REGISTRY,
            self.fetcher,
            self.resolutions,
            index=index_employer,
            search=search_workday,
            postings=self.reads,
            read=read_posting,
        )
        self.queued: list[Offer] = []
        self.service = PostingMatches(
            self.manual.get,
            self.offers,
            self.resolutions,
            self.reads,
            self.decisions,
            registry=REGISTRY,
            fetcher=self.fetcher,
            read_rank=stage.read_rank,
            on_hydrated=self.queued.append,
        )

    def attempt(
        self, run_key: str = KEY, urls: tuple[str, ...] = (URL_1, URL_2, URL_3)
    ) -> ResolutionAttempt:
        return self.resolutions.add_attempt(
            NewResolutionAttempt(
                offer_id=self.offer.id,
                run_key=run_key,
                input_hash="0" * 16,
                employer="Thales",
                status=ResolutionStatus.CANDIDATES_FOUND,
                cause=None,
                postings_seen=10,
            ),
            tuple(
                Candidate(rank, f"Architecte IA {rank}", "Paris", url, 900)
                for rank, url in enumerate(urls, start=1)
            ),
        )

    def read_top(self, run_key: str = KEY) -> StoredPostingRead:
        return self.reads.add(self.offer.id, run_key, 1, read_ok(URL_1, TOP_TEXT, TOP_APPLY))

    def current(self) -> Offer:
        return self.manual.get(self.offer.id)


@pytest.fixture
def rig() -> Rig:
    return Rig()


# ------------------------------------------------------------------------------- the proposal


def test_an_ok_top_read_is_the_proposal_and_the_offer_is_fetched(rig: Rig) -> None:
    rig.attempt()
    read = rig.read_top()

    match = rig.service.proposal(rig.offer)

    assert match is not None
    assert (match.read_id, match.host, match.title, match.location, match.rank) == (
        read.id,
        "careers.thalesgroup.com",
        "Architecte IA 1",
        "Paris",
        1,
    )
    assert rig.service.fetched_ids([rig.offer]) == {rig.offer.id}
    assert rig.fetcher.keys == []  # reading the proposal fetches nothing


def test_a_failed_top_read_proposes_nothing(rig: Rig) -> None:
    rig.attempt()
    rig.reads.add(rig.offer.id, KEY, 1, read_unreachable(URL_1, "network_error"))

    assert rig.service.proposal(rig.offer) is None
    assert rig.service.fetched_ids([rig.offer]) == frozenset()


def test_an_offer_without_an_attempt_or_already_hydrated_is_not_fetched(rig: Rig) -> None:
    assert rig.service.proposal(rig.offer) is None
    assert rig.service.fetched_ids([rig.offer]) == frozenset()
    assert rig.service.fetched_ids([]) == frozenset()
    rig.attempt()
    rig.read_top()
    pasted = rig.manual.hydrate(rig.offer.id, text="Pasted.", apply_url=None).offer

    assert rig.service.proposal(pasted) is None
    assert rig.service.fetched_ids([pasted]) == frozenset()


# -------------------------------------------------------------------------------- confirming


def test_confirming_drives_the_offer_with_the_read(rig: Rig, sink: RecordingSink) -> None:
    rig.attempt()
    read = rig.read_top()

    outcome = rig.service.confirm(rig.offer.display_no, read.id)

    offer = rig.current()
    assert (offer.hydration, offer.description, offer.apply_url) == ("driven", TOP_TEXT, TOP_APPLY)
    assert outcome.previous == "snippet_only"
    assert outcome.application_created is True
    assert rig.offer.id in rig.offers.applications
    assert [d.decision for d in rig.decisions.decisions] == [Decision.CONFIRMED]
    assert [queued.id for queued in rig.queued] == [rig.offer.id]
    assert rig.service.proposal(offer) is None
    [hydrated] = sink.by_event(HYDRATED_EVENT)
    assert hydrated.actor == "bruno"
    assert hydrated.payload["source"] == "careers"
    assert hydrated.payload["hydration"] == "driven"
    [decided] = sink.by_event(DECIDED_EVENT)
    assert decided.payload == {
        "display_no": rig.offer.display_no,
        "decision": "confirmed",
        "rank": 1,
        "host": "careers.thalesgroup.com",
    }
    assert "PROPULSE-MATCH-8b41" not in sink.dumps()
    assert rig.fetcher.keys == []


def test_a_stale_read_is_refused_and_nothing_is_written(rig: Rig) -> None:
    rig.attempt()
    rig.read_top()
    stale = UUID("01920000-0000-7000-8000-0000000000ff")

    with pytest.raises(PostingMatchChanged, match="read the Offer again"):
        rig.service.confirm(rig.offer.id, stale)
    with pytest.raises(PostingMatchChanged):
        rig.service.reject(rig.offer.id, stale)

    assert rig.current().hydration == "snippet_only"
    assert rig.decisions.decisions == []
    assert rig.fetcher.keys == []


def test_an_offer_pasted_meanwhile_is_refused(rig: Rig) -> None:
    rig.attempt()
    read = rig.read_top()
    rig.manual.hydrate(rig.offer.id, text="Pasted.", apply_url=None)

    with pytest.raises(OfferAlreadyHydrated, match="already holds its full text"):
        rig.service.confirm(rig.offer.id, read.id)
    with pytest.raises(OfferAlreadyHydrated):
        rig.service.reject(rig.offer.id, read.id)

    assert rig.current().description == "Pasted."
    assert rig.decisions.decisions == []


def test_an_unknown_offer_is_not_found(rig: Rig) -> None:
    with pytest.raises(OfferNotFound):
        rig.service.confirm(99, UUID(int=1))


def test_a_failing_hand_over_never_reaches_the_confirmation(rig: Rig, sink: RecordingSink) -> None:
    def explode(offer: Offer) -> None:
        raise RuntimeError("queue closed")

    rig.service = PostingMatches(
        rig.manual.get,
        rig.offers,
        rig.resolutions,
        rig.reads,
        rig.decisions,
        registry=REGISTRY,
        fetcher=rig.fetcher,
        read_rank=lambda run, employer, attempt, rank: None,
        on_hydrated=explode,
    )
    rig.attempt()
    read = rig.read_top()

    rig.service.confirm(rig.offer.id, read.id)

    assert rig.current().hydration == "driven"
    assert sink.by_event("offer.enqueue_failed")


# --------------------------------------------------------------------------------- rejecting


def test_rejecting_reads_rank_two_now_and_proposes_it(rig: Rig, sink: RecordingSink) -> None:
    attempt = rig.attempt()
    read = rig.read_top()

    match = rig.service.reject(rig.offer.id, read.id)

    assert match is not None
    assert (match.rank, match.title) == (2, "Architecte IA 2")
    assert len(rig.fetcher.keys) == 1  # one careers run for the walk
    assert rig.run.reads == [URL_2]
    [stored] = [r for r in rig.reads.reads if r.rank == 2]
    assert (stored.run_key, stored.read.description, stored.read.apply_url) == (
        attempt.run_key,
        THALES_DESCRIPTION,
        THALES_APPLY,
    )
    assert [(d.rank, d.decision, d.actor) for d in rig.decisions.decisions] == [
        (1, Decision.REJECTED, "bruno")
    ]
    assert rig.current().hydration == "snippet_only"
    assert [e.payload["rank"] for e in sink.by_event(POSTING_READ_EVENT)] == [2]


def test_an_unreadable_rank_two_is_recorded_and_rank_three_proposed(rig: Rig) -> None:
    rig.run.pages[URL_2] = NO_JSON_LD
    rig.attempt()
    read = rig.read_top()

    match = rig.service.reject(rig.offer.id, read.id)

    assert match is not None
    assert match.rank == 3
    assert rig.run.reads == [URL_2, URL_3]
    assert len(rig.fetcher.keys) == 1
    assert [(d.rank, d.decision, d.actor) for d in rig.decisions.decisions] == [
        (1, Decision.REJECTED, "bruno"),
        (2, Decision.UNREADABLE, "system"),
    ]


def test_a_candidate_already_read_is_not_read_again(rig: Rig) -> None:
    rig.attempt()
    read = rig.read_top()
    rig.reads.add(rig.offer.id, KEY, 2, read_ok(URL_2, "Deux.", f"{URL_2}/apply"))

    match = rig.service.reject(rig.offer.id, read.id)

    assert match is not None
    assert match.rank == 2
    assert rig.fetcher.keys == []


def test_rejecting_the_last_candidate_leaves_no_proposal(rig: Rig) -> None:
    rig.attempt(urls=(URL_1,))
    read = rig.read_top()

    assert rig.service.reject(rig.offer.id, read.id) is None
    assert rig.service.fetched_ids([rig.current()]) == frozenset()
    assert rig.fetcher.keys == []
    assert rig.current().hydration == "snippet_only"


def test_every_remaining_candidate_unreadable_leaves_no_proposal(rig: Rig) -> None:
    rig.run.pages.update({URL_2: NO_JSON_LD, URL_3: NO_JSON_LD})
    rig.attempt()
    read = rig.read_top()

    assert rig.service.reject(rig.offer.id, read.id) is None
    assert [d.decision for d in rig.decisions.decisions] == [
        Decision.REJECTED,
        Decision.UNREADABLE,
        Decision.UNREADABLE,
    ]


def test_a_company_no_longer_declared_goes_back_to_the_paste_path_and_is_never_read() -> None:
    # Story 8.6a: an entry revoked or removed takes its Offers back to the paste path; the
    # posting read before is no longer proposed, so it can be neither confirmed nor rejected.
    rig = Rig(company="Someone Else")
    rig.attempt()
    read = rig.read_top()

    assert rig.service.proposal(rig.current()) is None
    assert rig.service.fetched_ids([rig.current()]) == frozenset()
    with pytest.raises(PostingMatchChanged):
        rig.service.reject(rig.offer.id, read.id)
    assert rig.fetcher.keys == []


def test_a_rejected_url_in_a_later_attempt_is_skipped(rig: Rig) -> None:
    rig.attempt()
    first = rig.read_top()
    rig.service.reject(rig.offer.id, first.id)
    rig.attempt(LATER, (URL_1, URL_3))  # the rejected URL comes back at rank 1
    rig.reads.add(rig.offer.id, LATER, 2, read_ok(URL_3, "Trois.", f"{URL_3}/apply"))

    match = rig.service.proposal(rig.current())

    assert match is not None
    assert match.rank == 2
    assert rig.service.fetched_ids([rig.current()]) == {rig.offer.id}


def test_an_unreachable_rank_two_records_nothing_and_stops_the_walk(rig: Rig) -> None:
    rig.run.pages.pop(URL_2)  # answers 404: unreachable, transient
    rig.attempt()
    read = rig.read_top()

    assert rig.service.reject(rig.offer.id, read.id) is None

    assert rig.run.reads == [URL_2]  # rank 3 is not read
    assert [(d.rank, d.decision) for d in rig.decisions.decisions] == [(1, Decision.REJECTED)]
    [stored] = [r for r in rig.reads.reads if r.rank == 2]
    assert stored.read.status.value == "unreachable"
    assert rig.current().hydration == "snippet_only"


class _ExplodingOffers(MemoryOffers):
    def hydrate(self, *args: object, **kwargs: object) -> None:  # type: ignore[override]
        raise StoreUnavailable("the store failed to write the Offer")


def test_a_failed_hydration_records_no_confirmation_and_the_proposal_stands() -> None:
    rig = Rig()
    exploding = _ExplodingOffers()
    exploding.offers = rig.offers.offers
    rig.service = PostingMatches(
        rig.manual.get,
        exploding,
        rig.resolutions,
        rig.reads,
        rig.decisions,
        registry=REGISTRY,
        fetcher=rig.fetcher,
        read_rank=lambda run, employer, attempt, rank: None,
        on_hydrated=rig.queued.append,
    )
    rig.attempt()
    read = rig.read_top()

    with pytest.raises(StoreUnavailable):
        rig.service.confirm(rig.offer.id, read.id)

    assert rig.decisions.decisions == []
    assert rig.queued == []
    match = rig.service.proposal(rig.current())
    assert match is not None
    assert match.read_id == read.id


class _BrokenFetcher(FakeFetcher):
    def run(self, run_key: str) -> AbstractContextManager[CareersRun]:  # type: ignore[override]
        raise RuntimeError("the careers fetcher could not open a run")


def test_a_walk_that_raises_keeps_the_rejection_and_answers_the_pane(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service = PostingMatches(
        rig.manual.get,
        rig.offers,
        rig.resolutions,
        rig.reads,
        rig.decisions,
        registry=REGISTRY,
        fetcher=_BrokenFetcher(rig.run),
        read_rank=lambda run, employer, attempt, rank: None,
    )
    rig.attempt()
    read = rig.read_top()

    assert rig.service.reject(rig.offer.id, read.id) is None

    assert [d.decision for d in rig.decisions.decisions] == [Decision.REJECTED]
    [failed] = sink.by_event(WALK_FAILED_EVENT)
    assert failed.level == "error"
    assert failed.payload["error_type"] == "RuntimeError"
