"""Story 8.6a: proposals declared, set aside, excluded or revoked; the live registry."""

from collections.abc import Callable, Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer, OfferHydration
from propulse.domain.posting_match import Decision
from propulse.domain.registry_proposals import (
    DeclarationAction,
    MatchedPosting,
    NewProbe,
    ProbeOutcome,
    Provenance,
    StoredProbe,
    company_hash,
    company_key,
)
from propulse.pipeline.registry import READ_FAILED_EVENT, SHADOWED_EVENT, LiveRegistry
from propulse.pipeline.registry_proposals import (
    ACCEPTED_EVENT,
    CONFIRM_FAILED_EVENT,
    EXCLUDED_EVENT,
    MATCH_REJECTED_EVENT,
    QUEUE_FAILED_EVENT,
    REJECTED_EVENT,
    REVOKED_EVENT,
    RegistryProposals,
)
from propulse.ports.errors import (
    EmployerAlreadyDeclared,
    EntryNotActive,
    OfferNotFound,
    OfferNotInEvidence,
    PostingUnreadable,
    ProposalNotPending,
    StoreUnavailable,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.registry import MemoryEmployerRegistry, digest_offer
from tests.fixtures.resolution import MemoryPostingMatches

SECRET = b"\x05" * 32
URL = "https://jobs.lever.co/adventureworks/c94ba45c-ea6f-cfae-d4c0-769f8a002651"
URL_2 = "https://jobs.lever.co/adventureworks/831b9d61-748f-0041-7fba-be701fe2c6b3"
OFFER = digest_offer("Adventure Works", "Delivery Lead", location="Brussels", number=7)
OTHER = digest_offer("Adventure Works", "Backend Engineer", location="Lyon", number=8)
UNMATCHED = digest_offer("Adventure Works", "Chef", number=10)
UNRELATED = digest_offer("Litware", "Network Engineer", number=9)
MATCH = MatchedPosting(OFFER.id, "Delivery Lead", "Brussels", URL, 1000)
MATCH_2 = MatchedPosting(OTHER.id, "Backend Engineer", "Lyon", URL_2, 1000)
ENTRY = Employer(
    name="Adventure Works", aliases=("Adventure Works",), kind=AtsKind.LEVER, board="adventureworks"
)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Harness:
    """The service over an in-memory store, its offers and the calls it made."""

    def __init__(self, file: EmployerRegistry | None = None) -> None:
        self.store = MemoryEmployerRegistry()
        self.live = LiveRegistry(file or EmployerRegistry(), self.store, lambda: SECRET)
        self.offers = [OFFER, OTHER, UNMATCHED, UNRELATED]
        self.decisions = MemoryPostingMatches()
        self.confirmed: list[tuple[UUID, Employer, str]] = []
        self.confirm_error: Exception | None = None
        self.service = self.build()

    def build(self, **changes: object) -> RegistryProposals:
        wiring: dict[str, object] = {
            "decisions": self.decisions,
            "secret": lambda: SECRET,
            "invalidate": self.live.invalidate,
            "requeue": self.requeue,
            "confirm": self.confirm,
            **changes,
        }
        return RegistryProposals(
            self.store,
            self.live.merged,
            self.live.strict,
            lambda: list(self.offers),
            self.get,
            **wiring,  # type: ignore[arg-type]
        )

    def get(self, ref: UUID | int) -> Offer:
        found = next((o for o in self.offers if ref in {o.id, o.display_no}), None)
        if found is None:
            raise OfferNotFound("no Offer")
        return found

    def requeue(self, only: Callable[[str], bool]) -> int:
        # The sweep reads the registry as it is now, narrowed to the employer just declared.
        registry = self.live.current()
        return sum(
            1
            for offer in self.offers
            if registry.employer_for(offer.company) and only(offer.company)
        )

    def confirm(self, offer_id: UUID, entry: Employer, url: str) -> OfferHydration:
        if self.confirm_error is not None:
            raise self.confirm_error
        self.confirmed.append((offer_id, entry, url))
        offer = self.get(offer_id).model_copy(update={"hydration": "driven"})
        return OfferHydration(offer=offer, previous="snippet_only", application_created=True)

    def propose(
        self, company: str = "Adventure Works", slug: str = "adventureworks"
    ) -> StoredProbe:
        return self.store.add_probe(
            NewProbe(
                company=company,
                company_key=company_key(company),
                kind=AtsKind.LEVER,
                slug=slug,
                outcome=ProbeOutcome.PROPOSED,
                cause=None,
                matches=(MATCH, MATCH_2),
                run_key="0" * 16,
            )
        )


def test_a_pending_proposal_is_shown_once_per_company_with_its_board_and_link() -> None:
    harness = Harness()
    first = harness.propose()
    harness.propose(slug="adventure-works")
    harness.store.add_probe(
        NewProbe(
            "Litware",
            "litware",
            AtsKind.GREENHOUSE,
            "litware",
            ProbeOutcome.NOT_FOUND,
            "x",
            (),
            "0" * 16,
        )
    )

    state = harness.service.state()

    assert [p.id for p in state.proposals] == [first.id]
    (view,) = state.proposals
    assert (view.employer, view.kind, view.board) == (
        "Adventure Works",
        AtsKind.LEVER,
        "jobs.lever.co/adventureworks",
    )
    assert view.board_url == "https://jobs.lever.co/adventureworks"
    assert view.match == MATCH
    assert state.accepted == ()


def test_accepting_from_the_morning_list_declares_and_queues_that_employers_offers(
    sink: RecordingSink,
) -> None:
    harness = Harness()
    harness.offers.append(digest_offer("Thales", "Architecte IA", number=11))
    harness.live = LiveRegistry(
        EmployerRegistry((Employer(name="Thales", aliases=("Thales",), kind=AtsKind.PHENOM),)),
        harness.store,
        lambda: SECRET,
    )
    harness.service = harness.build(invalidate=harness.live.invalidate)
    proposal = harness.propose()
    harness.live.current()  # cached before the acceptance

    outcome = harness.service.accept(proposal.id)

    (row,) = harness.store.stored_declarations
    assert (row.action, row.provenance, row.entry, row.probe_id) == (
        DeclarationAction.ACCEPTED,
        Provenance.PROBE,
        ENTRY,
        proposal.id,
    )
    assert row.evidence == (MATCH, MATCH_2)
    assert outcome.queued == 3  # Adventure Works' three offers, not Thales'
    assert outcome.confirmed is None  # the morning list confirms no match
    assert harness.live.current().employer_for("Adventure Works") == ENTRY  # cache invalidated
    (entry,) = sink.by_event(ACCEPTED_EVENT)
    assert entry.actor == "bruno"
    assert entry.payload["company"] == company_hash("Adventure Works", SECRET)
    assert "Adventure" not in sink.dumps()


def test_accepting_from_the_brief_also_confirms_that_offers_match() -> None:
    harness = Harness()
    proposal = harness.propose()

    outcome = harness.service.accept(proposal.id, offer=OFFER.display_no)

    assert harness.confirmed == [(OFFER.id, ENTRY, URL)]  # the posting shown, its reader
    assert outcome.confirmed is not None
    assert outcome.confirmed.offer.hydration == "driven"


def test_an_offer_outside_the_evidence_is_refused_before_anything_is_written() -> None:
    harness = Harness()
    proposal = harness.propose()

    with pytest.raises(OfferNotInEvidence):
        harness.service.accept(proposal.id, offer=UNMATCHED.display_no)
    with pytest.raises(OfferNotInEvidence):
        harness.service.reject_match(proposal.id, UNMATCHED.display_no)
    with pytest.raises(OfferNotFound):
        harness.service.accept(proposal.id, offer=999)
    assert harness.store.stored_declarations == []
    assert harness.decisions.decisions == []


def test_a_read_that_fails_after_acceptance_leaves_the_entry_declared(sink: RecordingSink) -> None:
    harness = Harness()
    harness.confirm_error = PostingUnreadable("jobs.lever.co")
    proposal = harness.propose()

    outcome = harness.service.accept(proposal.id, offer=OFFER.id)

    assert outcome.confirmed is None
    assert len(harness.store.stored_declarations) == 1
    assert sink.by_event(CONFIRM_FAILED_EVENT)[0].offer_id == OFFER.id


def test_a_requeue_that_fails_leaves_the_entry_declared(sink: RecordingSink) -> None:
    harness = Harness()

    def broken(only: Callable[[str], bool]) -> int:
        raise StoreUnavailable("down")

    harness.service = harness.build(requeue=broken)
    assert harness.service.accept(harness.propose().id).queued == 0
    assert sink.by_event(QUEUE_FAILED_EVENT)


def test_an_acceptance_never_falls_back_to_the_file_alone() -> None:
    harness = Harness()
    proposal = harness.propose()
    harness.store.fail = StoreUnavailable("down")
    harness.store.probe = lambda probe_id: proposal  # type: ignore[method-assign]

    with pytest.raises(StoreUnavailable):
        harness.service.accept(proposal.id)


def test_a_decided_or_unknown_proposal_cannot_be_decided_again() -> None:
    harness = Harness()
    proposal = harness.propose()
    harness.service.reject(proposal.id)

    for decide in (harness.service.accept, harness.service.reject, harness.service.exclude):
        with pytest.raises(ProposalNotPending):
            decide(proposal.id)
        with pytest.raises(ProposalNotPending):
            decide(uuid7())
    assert len(harness.store.stored_declarations) == 1


def test_rejecting_the_board_records_it_and_the_proposal_is_gone(sink: RecordingSink) -> None:
    harness = Harness()
    proposal = harness.propose()

    row = harness.service.reject(proposal.id)

    assert (row.action, row.probe_id) == (DeclarationAction.REJECTED, proposal.id)
    assert harness.service.state().proposals == ()
    assert sink.by_event(REJECTED_EVENT)[0].status == "rejected"


def test_setting_one_offers_match_aside_keeps_the_board(sink: RecordingSink) -> None:
    harness = Harness()
    proposal = harness.propose()

    decision = harness.service.reject_match(proposal.id, OFFER.display_no)

    assert (decision.offer_id, decision.url, decision.decision, decision.run_key) == (
        OFFER.id,
        URL,
        Decision.REJECTED,
        proposal.run_key,
    )
    assert harness.store.stored_declarations == []  # the board is not rejected
    (view,) = harness.service.state().proposals
    assert view.matches == (MATCH_2,)  # that offer's match is gone, the other stands
    harness.service.reject_match(proposal.id, OTHER.display_no)
    assert harness.service.state().proposals == ()  # nothing left to show, still not rejected
    assert sink.by_event(MATCH_REJECTED_EVENT)[0].offer_id == OFFER.id


def test_excluding_a_company_stops_its_proposals(sink: RecordingSink) -> None:
    harness = Harness()
    proposal = harness.propose()

    row = harness.service.exclude(proposal.id)

    assert (row.action, row.entry, row.company) == (
        DeclarationAction.EXCLUDED,
        None,
        "Adventure Works",
    )
    assert harness.service.state().proposals == ()
    assert sink.by_event(EXCLUDED_EVENT)


def test_an_entry_already_declared_by_name_or_board_cannot_be_accepted() -> None:
    by_name = EmployerRegistry(
        (Employer(name="AW", aliases=("Adventure Works",), kind=AtsKind.LEVER, board="aw"),)
    )
    by_board = EmployerRegistry(
        (Employer(name="AWX", aliases=("AWX",), kind=AtsKind.LEVER, board="AdventureWorks"),)
    )
    for file in (by_name, by_board):
        harness = Harness(file)
        proposal = harness.propose()
        with pytest.raises(EmployerAlreadyDeclared):
            harness.service.accept(proposal.id)
        assert harness.store.stored_declarations == []


def test_revoking_appends_a_row_and_the_entry_leaves_the_registry(sink: RecordingSink) -> None:
    harness = Harness()
    accepted = harness.service.accept(harness.propose().id).entry
    assert harness.live.current().employer_for("Adventure Works") == ENTRY

    revoked = harness.service.revoke(accepted.id)

    assert [d.action for d in harness.store.stored_declarations] == [
        DeclarationAction.ACCEPTED,
        DeclarationAction.REVOKED,
    ]
    assert (revoked.entry_id, revoked.entry) == (accepted.id, ENTRY)
    assert harness.live.current().employer_for("Adventure Works") is None  # cache invalidated
    assert harness.service.state().accepted == ()
    assert sink.by_event(REVOKED_EVENT)[0].payload["entry_id"] == str(accepted.id)
    with pytest.raises(EntryNotActive):
        harness.service.revoke(accepted.id)


def test_a_file_edit_after_acceptance_shadows_the_entry_and_boot_never_fails(
    sink: RecordingSink,
) -> None:
    harness = Harness()
    accepted = harness.service.accept(harness.propose().id).entry
    file_entry = Employer(
        name="Adventure Works Group",
        aliases=("Adventure Works",),
        kind=AtsKind.GREENHOUSE,
        board="x",
    )
    edited = Harness(EmployerRegistry((file_entry,)))
    edited.store.stored_declarations = list(harness.store.stored_declarations)

    state = edited.service.state()
    edited.live.invalidate()
    edited.live.current()  # read twice: reported once

    assert edited.live.current().employer_for("Adventure Works") == file_entry
    assert [e.id for e in state.shadowed] == [accepted.id]
    assert state.accepted == ()
    assert len(sink.by_event(SHADOWED_EVENT)) == 1


def test_the_merge_is_cached_until_a_declaration_is_written() -> None:
    harness = Harness()
    reads = [0]
    real = harness.store.declarations

    def counted() -> list:  # type: ignore[type-arg]
        reads[0] += 1
        return real()

    harness.store.declarations = counted  # type: ignore[method-assign]
    harness.live.current()
    harness.live.current()
    assert reads[0] == 1
    harness.live.invalidate()
    harness.live.current()
    assert reads[0] == 2


def test_a_store_that_cannot_be_read_leaves_the_file_alone_uncached(sink: RecordingSink) -> None:
    file = EmployerRegistry((ENTRY,))
    store = MemoryEmployerRegistry(fail=StoreUnavailable("down"))
    live = LiveRegistry(file, store, lambda: SECRET)

    assert live.current() == file
    assert sink.by_event(READ_FAILED_EVENT)[0].payload["error_type"] == "StoreUnavailable"
    with pytest.raises(StoreUnavailable):
        live.strict()
    store.fail = None
    assert live.current() == file  # read again once the store answers
    assert live.file == file
