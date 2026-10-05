"""Story 9.3: a clear match confirms itself, and ``Ce n'est pas elle`` takes it back."""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.domain.applications import ApplicationStatus
from propulse.domain.clear_match import ClearMatchRule
from propulse.domain.hashing import short_hash
from propulse.domain.offers import LINKEDIN_SOURCE, Hydration, Offer, OfferHydration, RawOffer
from propulse.domain.posting_match import (
    Decision,
    MatchDecision,
    MatchReason,
    NewMatchDecision,
)
from propulse.domain.postings import StoredPostingRead, read_ok, read_unparseable
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionAttempt,
    ResolutionStatus,
)
from propulse.pipeline.manual_offer import HYDRATED_EVENT, ManualOfferService
from propulse.pipeline.posting_match import (
    AUTO_CONFIRM_FAILED_EVENT,
    DECIDED_EVENT,
    REVERTED_EVENT,
    PostingMatches,
)
from propulse.pipeline.resolution import ResolveStage
from propulse.ports.errors import (
    MatchKeptSubmitted,
    OfferAlreadyHydrated,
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
URL_1, URL_2 = (f"{BASE}/R{rank}/Architecte-IA" for rank in (1, 2))
KEY = "a" * 16
TOP_TEXT = "PROPULSE-CLEAR-93a7: Thales designs retrieval platforms with Python and Docker."
SNIPPET = "Thales designs retrieval platforms using Python."
"""Its distinctive words are in the posting's text: the content supports the match."""
TOP_APPLY = f"{URL_1}/apply"
TITLE = "Architecte IA Cloud Senior Data H/F"
TOP = "Architecte IA Cloud Senior Data"


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The service over memory stores, with the default thresholds unless told otherwise."""

    def __init__(
        self,
        *,
        rule: ClearMatchRule | None = ClearMatchRule(),  # noqa: B008 - frozen, compared only
        company: str = "Thales",
        location: str | None = "Paris",
    ) -> None:
        self.offers = MemoryOffers()
        self.offer = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id="9393",
                title=TITLE,
                company=company,
                location=location,
                listing_url="https://www.linkedin.com/jobs/view/9393",
                snippet=SNIPPET,
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        self.manual = ManualOfferService(self.offers)
        self.resolutions = MemoryResolutions()
        self.reads = MemoryPostingReads()
        self.decisions = MemoryPostingMatches()
        self.run = FakeRun(pages={URL_2: THALES_PAGE})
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
            rule=rule,
            application=self.offers.applications.get,
        )

    def attempt(self, *candidates: Candidate) -> ResolutionAttempt:
        return self.resolutions.add_attempt(
            NewResolutionAttempt(
                offer_id=self.offer.id,
                run_key=KEY,
                input_hash="0" * 16,
                employer="Thales",
                status=ResolutionStatus.CANDIDATES_FOUND,
                cause=None,
                postings_seen=10,
            ),
            candidates or (Candidate(1, TOP, "Paris, France", URL_1, 1000),),
        )

    def read_top(self) -> StoredPostingRead:
        return self.reads.add(self.offer.id, KEY, 1, read_ok(URL_1, TOP_TEXT, TOP_APPLY))

    def current(self) -> Offer:
        return self.manual.get(self.offer.id)

    def confirmed(self) -> StoredPostingRead:
        """A clear match, confirmed by itself."""
        self.attempt()
        read = self.read_top()
        assert self.service.auto_confirm(self.offer) is True
        return read

    def submit(self) -> None:
        application = self.offers.applications[self.offer.id]
        self.offers.applications[self.offer.id] = application.model_copy(
            update={"status": ApplicationStatus.SUBMITTED_MANUALLY}
        )


@pytest.fixture
def rig() -> Rig:
    return Rig()


def runner_up(similarity: int) -> Candidate:
    """Rank 2 at ``similarity`` per mille: 4 of the Offer's 5 tokens, or all of them."""
    titles = {800: "Architecte IA Cloud Senior", 1000: TOP}
    return Candidate(2, titles[similarity], "Paris", URL_2, similarity)


# --------------------------------------------------------------------------- it confirms


def test_a_clear_match_confirms_itself_as_the_user_would(rig: Rig, sink: RecordingSink) -> None:
    rig.confirmed()

    offer = rig.current()
    assert (offer.hydration, offer.description, offer.apply_url) == ("driven", TOP_TEXT, TOP_APPLY)
    assert rig.offer.id in rig.offers.applications
    [decision] = rig.decisions.decisions
    assert (decision.decision, decision.actor, decision.reason, decision.rank) == (
        Decision.CONFIRMED,
        "system",
        MatchReason.CLEAR_MATCH,
        1,
    )
    assert [queued.id for queued in rig.queued] == [rig.offer.id]  # scored again
    [hydrated] = sink.by_event(HYDRATED_EVENT)
    assert (hydrated.actor, hydrated.payload["source"]) == ("system", "careers")
    [decided] = sink.by_event(DECIDED_EVENT)
    assert decided.actor == "system"
    assert decided.payload == {
        "display_no": rig.offer.display_no,
        "decision": "confirmed",
        "rank": 1,
        "host": "careers.thalesgroup.com",
        "reason": "clear_match",
        "similarity": 1000,
        "margin": None,
        "location": "compatible",
        "vetoed": False,
        "support": "snippet",
    }
    assert "PROPULSE-CLEAR-93a7" not in sink.dumps()  # never the posting text
    assert TITLE not in sink.dumps()
    assert rig.fetcher.keys == []  # nothing new is read


def test_its_runner_up_exactly_at_the_margin_lets_it_confirm(rig: Rig, sink: RecordingSink) -> None:
    rig.attempt(Candidate(1, TOP, "Paris", URL_1, 1000), runner_up(800))
    rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is True
    [decided] = sink.by_event(DECIDED_EVENT)
    assert decided.payload["margin"] == 200


def test_the_list_and_the_brief_name_the_posting_used(rig: Rig) -> None:
    read = rig.confirmed()

    match = rig.service.auto_match(rig.current())

    assert match is not None
    assert (match.read_id, match.host, match.title, match.location, match.url, match.rank) == (
        read.id,
        "careers.thalesgroup.com",
        TOP,
        "Paris, France",
        URL_1,
        1,
    )
    assert match.rejectable is True
    assert rig.service.auto_confirmed_ids([rig.current()]) == {rig.offer.id}
    assert rig.service.proposal(rig.current()) is None  # driven: nothing awaits a click


# ------------------------------------------------------------------------------ it waits


@pytest.mark.parametrize(
    "candidates",
    [
        (Candidate(1, "Architecte IA Cloud Senior", "Paris", URL_1, 800),),
        (Candidate(1, TOP, None, URL_1, 1000),),
        (Candidate(1, TOP, "France", URL_1, 1000),),
        (Candidate(1, TOP, "Lyon", URL_1, 600),),
        (Candidate(1, TOP, "Paris", URL_1, 1000), runner_up(1000)),
    ],
    ids=["below-threshold", "no-location", "vague-location", "discordant", "close-runner-up"],
)
def test_any_other_proposal_waits_for_the_user(rig: Rig, candidates: tuple[Candidate, ...]) -> None:
    rig.attempt(*candidates)
    read = rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is False

    assert rig.current().hydration == "snippet_only"
    assert rig.decisions.decisions == []
    match = rig.service.proposal(rig.current())
    assert match is not None
    assert match.read_id == read.id  # it waits for That's the one or Not this one


def test_an_offer_without_location_waits(sink: RecordingSink) -> None:
    rig = Rig(location=None)
    rig.attempt()
    rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is False
    assert sink.by_event(DECIDED_EVENT) == []


def test_a_failed_read_confirms_nothing(rig: Rig) -> None:
    rig.attempt()
    rig.reads.add(rig.offer.id, KEY, 1, read_unparseable(URL_1, "no_job_posting"))

    assert rig.service.auto_confirm(rig.offer) is False
    assert rig.current().hydration == "snippet_only"


def test_the_switch_off_confirms_nothing() -> None:
    rig = Rig(rule=None)
    rig.attempt()
    rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is False
    assert rig.current().hydration == "snippet_only"
    assert rig.decisions.decisions == []


def test_an_undeclared_employer_is_never_confirmed() -> None:
    rig = Rig(company="Someone Else")
    rig.attempt()
    rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is False
    assert rig.current().hydration == "snippet_only"


def test_an_offer_already_hydrated_is_left_alone(rig: Rig) -> None:
    rig.attempt()
    rig.read_top()
    rig.manual.hydrate(rig.offer.id, text="Pasted.", apply_url=None)

    assert rig.service.auto_confirm(rig.offer) is False
    assert rig.current().description == "Pasted."


def test_a_failure_is_emitted_and_never_raised(rig: Rig, sink: RecordingSink) -> None:
    rig.attempt()
    rig.read_top()

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("the store failed")

    rig.offers.hydrate = explode  # type: ignore[method-assign]

    assert rig.service.auto_confirm(rig.offer) is False
    [failed] = sink.by_event(AUTO_CONFIRM_FAILED_EVENT)
    assert failed.payload["error_type"] == "RuntimeError"
    assert rig.decisions.decisions == []


# ----------------------------------------------------------------------- Ce n'est pas elle


def test_rejecting_it_walks_the_existing_flow_and_is_recorded(
    rig: Rig, sink: RecordingSink
) -> None:
    rig.attempt(Candidate(1, TOP, "Paris", URL_1, 1000), runner_up(800))
    read = rig.read_top()
    assert rig.service.auto_confirm(rig.offer) is True
    rig.queued.clear()

    match = rig.service.reject(rig.offer.display_no, read.id, automatic=True)

    offer = rig.current()
    assert (offer.hydration, offer.description, offer.apply_url) == ("snippet_only", None, None)
    assert rig.offer.id in rig.offers.applications  # kept, but nothing can be copied or filled
    assert [(d.rank, d.decision, d.actor, d.reason) for d in rig.decisions.decisions] == [
        (1, Decision.CONFIRMED, "system", MatchReason.CLEAR_MATCH),
        (1, Decision.REJECTED, "bruno", MatchReason.OVERRIDES_CLEAR_MATCH),
    ]
    assert match is not None
    assert match.rank == 2  # the 8.4b walk read rank 2 and proposes it
    assert rig.run.reads == [URL_2]
    [rank_two] = [r for r in rig.reads.reads if r.rank == 2]
    assert (rank_two.read.description, rank_two.read.apply_url) == (
        THALES_DESCRIPTION,
        THALES_APPLY,
    )
    assert [queued.id for queued in rig.queued] == [rig.offer.id]  # scored again on its snippet
    assert rig.service.auto_match(offer) is None
    assert rig.service.auto_confirmed_ids([offer]) == frozenset()
    rejected = sink.by_event(DECIDED_EVENT)[-1]
    assert (rejected.actor, rejected.payload["reason"]) == ("bruno", "overrides_clear_match")


def test_the_next_candidate_is_never_confirmed_by_itself(rig: Rig) -> None:
    rig.attempt(
        Candidate(1, TOP, "Paris", URL_1, 1000),
        Candidate(2, TOP, "Paris", URL_2, 1000),
    )
    read = rig.read_top()
    rig.service.reject(rig.offer.id, read.id)  # the user says no before anything confirmed
    rig.reads.add(rig.offer.id, KEY, 2, read_ok(URL_2, "Deux.", f"{URL_2}/apply"))

    assert rig.service.auto_confirm(rig.offer) is False
    assert rig.current().hydration == "snippet_only"


def test_after_an_override_nothing_confirms_itself_again(rig: Rig) -> None:
    read = rig.confirmed()
    rig.service.reject(rig.offer.id, read.id, automatic=True)

    assert rig.service.auto_confirm(rig.current()) is False
    assert rig.current().hydration == "snippet_only"


def test_a_submitted_offer_keeps_its_posting(rig: Rig) -> None:
    read = rig.confirmed()
    rig.submit()

    match = rig.service.auto_match(rig.current())
    assert match is not None
    assert match.rejectable is False
    with pytest.raises(MatchKeptSubmitted, match="already marked submitted"):
        rig.service.reject(rig.offer.id, read.id, automatic=True)

    assert rig.current().hydration == "driven"
    assert len(rig.decisions.decisions) == 1


def test_a_stale_read_is_refused_and_nothing_is_written(rig: Rig) -> None:
    rig.confirmed()

    with pytest.raises(PostingMatchChanged):
        rig.service.reject(
            rig.offer.id, UUID("01920000-0000-7000-8000-0000000000ff"), automatic=True
        )

    assert rig.current().hydration == "driven"
    assert len(rig.decisions.decisions) == 1


def test_a_text_changed_meanwhile_is_no_longer_a_clear_match(rig: Rig) -> None:
    read = rig.confirmed()
    rig.offers.hydrate(rig.offer.id, description="Read again.", apply_url=None, hydration="driven")

    assert rig.service.auto_match(rig.current()) is None
    with pytest.raises(OfferAlreadyHydrated):
        rig.service.reject(rig.offer.id, read.id, automatic=True)
    assert rig.current().description == "Read again."


def test_the_user_s_own_confirmation_is_not_an_automatic_one(rig: Rig) -> None:
    Rig.attempt(rig)
    read = rig.read_top()
    rig.service.confirm(rig.offer.id, read.id)

    assert rig.service.auto_match(rig.current()) is None
    assert rig.service.auto_confirmed_ids([rig.current()]) == frozenset()
    with pytest.raises(OfferAlreadyHydrated):
        rig.service.reject(rig.offer.id, read.id)


# ------------------------------------------------------------------------------ the races


def test_a_plain_rejection_that_lost_the_race_is_refused(rig: Rig) -> None:
    read = rig.confirmed()  # confirmed automatically while the user looked at the proposal

    with pytest.raises(PostingMatchChanged, match="read the Offer again"):
        rig.service.reject(rig.offer.id, read.id)

    assert rig.current().hydration == "driven"
    assert len(rig.decisions.decisions) == 1


def test_a_confirmation_that_lost_the_race_succeeds(rig: Rig) -> None:
    read = rig.confirmed()

    outcome = rig.service.confirm(rig.offer.id, read.id)

    assert outcome.offer.hydration == "driven"
    assert outcome.application_created is False
    assert len(rig.decisions.decisions) == 1  # nothing more is written


def test_a_rejection_named_automatic_on_a_proposal_is_refused(rig: Rig) -> None:
    rig.attempt()
    read = rig.read_top()

    with pytest.raises(PostingMatchChanged):
        rig.service.reject(rig.offer.id, read.id, automatic=True)

    assert rig.decisions.decisions == []


class _PastedMeanwhile(MemoryOffers):
    """An Offer store where a paste lands between the check and the write."""

    def hydrate(
        self,
        offer_id: UUID,
        *,
        description: str,
        apply_url: str | None,
        hydration: Hydration,
        expected: Hydration | None = None,
    ) -> OfferHydration | None:
        if expected == "snippet_only":
            super().hydrate(offer_id, description="Pasted.", apply_url=None, hydration="pasted")
        return super().hydrate(
            offer_id,
            description=description,
            apply_url=apply_url,
            hydration=hydration,
            expected=expected,
        )


def test_a_paste_landing_before_the_write_is_never_overwritten(sink: RecordingSink) -> None:
    rig = Rig()
    pasted = _PastedMeanwhile()
    pasted.offers = rig.offers.offers
    pasted.applications = rig.offers.applications
    rig.service = PostingMatches(
        rig.manual.get,
        pasted,
        rig.resolutions,
        rig.reads,
        rig.decisions,
        registry=REGISTRY,
        fetcher=rig.fetcher,
        read_rank=lambda run, employer, attempt, rank: None,
        rule=ClearMatchRule(),
    )
    rig.attempt()
    rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is False

    stored = pasted.get(rig.offer.id)
    assert stored is not None
    assert (stored.hydration, stored.description) == ("pasted", "Pasted.")
    assert rig.decisions.decisions == []
    assert sink.by_event(AUTO_CONFIRM_FAILED_EVENT) == []


class _RefusingDecisions(MemoryPostingMatches):
    def add(self, decision: NewMatchDecision) -> MatchDecision:
        raise StoreUnavailable("the store failed to record the match decision")


def test_a_decision_that_cannot_be_stored_takes_its_text_back(sink: RecordingSink) -> None:
    rig = Rig()
    rig.service = PostingMatches(
        rig.manual.get,
        rig.offers,
        rig.resolutions,
        rig.reads,
        _RefusingDecisions(),
        registry=REGISTRY,
        fetcher=rig.fetcher,
        read_rank=lambda run, employer, attempt, rank: None,
        rule=ClearMatchRule(),
    )
    rig.attempt()
    rig.read_top()

    assert rig.service.auto_confirm(rig.offer) is False

    assert (rig.current().hydration, rig.current().description) == ("snippet_only", None)
    assert sink.by_event(AUTO_CONFIRM_FAILED_EVENT)


def test_the_hand_over_runs_once_the_revert_is_stored_whatever_follows(rig: Rig) -> None:
    read = rig.confirmed()
    rig.queued.clear()

    def broken(offer: Offer) -> None:
        raise StoreUnavailable("the store failed to read the proposal")

    rig.service.proposal = broken  # type: ignore[assignment, method-assign]

    with pytest.raises(StoreUnavailable):
        rig.service.reject(rig.offer.id, read.id, automatic=True)

    assert rig.current().hydration == "snippet_only"
    assert [queued.id for queued in rig.queued] == [rig.offer.id]


def test_rejecting_it_works_after_a_later_attempt(rig: Rig) -> None:
    # A registry edit or a new resolution version stores another attempt: the latest decision
    # still says the match was automatic.
    read = rig.confirmed()
    rig.resolutions.add_attempt(
        NewResolutionAttempt(
            offer_id=rig.offer.id,
            run_key="b" * 16,
            input_hash="1" * 16,
            employer="Thales",
            status=ResolutionStatus.CANDIDATES_FOUND,
            cause=None,
            postings_seen=4,
        ),
        (Candidate(1, TOP, "Paris", URL_1, 1000), Candidate(2, TOP, "Paris", URL_2, 1000)),
    )

    assert rig.service.auto_match(rig.current()) is not None
    match = rig.service.reject(rig.offer.id, read.id, automatic=True)

    assert rig.current().hydration == "snippet_only"
    assert match is not None
    assert (match.rank, match.read_id != read.id) == (2, True)


def test_the_revert_is_emitted_with_the_text_s_hash_only(rig: Rig, sink: RecordingSink) -> None:
    read = rig.confirmed()

    rig.service.reject(rig.offer.id, read.id, automatic=True)

    [reverted] = sink.by_event(REVERTED_EVENT)
    assert reverted.input_hash == short_hash(TOP_TEXT)
    assert reverted.payload["previous_hydration"] == "driven"
    assert reverted.payload["hydration"] == "snippet_only"
    assert "PROPULSE-CLEAR-93a7" not in sink.dumps()
