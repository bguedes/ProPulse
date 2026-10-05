"""The match, confirmed in one click: the posting found for an Offer, and Bruno's answer (8.4b).

:class:`PostingMatches` derives an Offer's current proposal
(:func:`~propulse.domain.posting_match.current_proposal`) from its latest resolution attempt,
the decisions stored for it and its candidates' posting reads; an Offer is ``fetched`` while it
is ``snippet_only`` and has one. Reading a proposal never fetches anything.

- :meth:`PostingMatches.confirm` takes the read Bruno saw. It refuses with
  :class:`~propulse.ports.errors.OfferAlreadyHydrated` when the Offer is no longer
  ``snippet_only``, and with :class:`~propulse.ports.errors.PostingMatchChanged` when that read
  is no longer the proposal; nothing is written then. Otherwise it stores the read's
  description and apply URL on the Offer as ``driven`` (its first hydration creates its
  Application), and only then appends the ``confirmed`` decision, so a failed hydration leaves
  the proposal standing; it emits ``offer.hydrated`` (actor ``bruno``, source ``careers``, the
  text's hash only) and hands the Offer over to be scored again, as a paste.
- :meth:`PostingMatches.reject` is guarded the same way. It appends ``rejected``, then walks the
  remaining candidates by rank: one without an ``ok`` read is read now, through the resolution
  stage's reader, inside one careers fetcher run opened on the first such read; an
  ``unparseable`` or ``empty_description`` read appends ``unreadable`` and the walk moves on. An
  ``unreachable`` read appends nothing and stops the walk: the overnight sweep reads that
  candidate again after ``RETRY_AFTER``. It stops too at the first ``ok`` read or when no
  candidate is left, and answers the new proposal, or ``None``. The rejection is stored before
  the walk, so a walk that raises is emitted as ``offer.posting_match_walk_failed``, by type
  name, and the proposal is answered as it stands.

Each decision emits ``offer.posting_match_decided`` (the decision, the rank, the host). Offer
and posting text are never emitted. Confirmations and rejections are serialised by one lock.
"""

import threading
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from types import MappingProxyType
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.employers import Employer, RegistryLike, registry_now
from propulse.domain.hashing import short_hash
from propulse.domain.hosts import host_of
from propulse.domain.offers import Hydration, Offer, OfferHydration, PostingMatch
from propulse.domain.posting_match import (
    SNIPPET_ONLY,
    UNKNOWN_HOST,
    Decision,
    DecisionActor,
    NewMatchDecision,
    Proposal,
    current_proposal,
    decision_for,
    next_undecided,
    reject_run_key,
)
from propulse.domain.postings import ReadStatus, StoredPostingRead
from propulse.domain.resolution import ResolutionAttempt
from propulse.pipeline.manual_offer import ENQUEUE_FAILED_EVENT, HYDRATED_EVENT
from propulse.ports.careers import CareersFetcher, CareersRun
from propulse.ports.errors import OfferAlreadyHydrated, OfferNotFound, PostingMatchChanged
from propulse.ports.offers import OfferRepository
from propulse.ports.posting_matches import PostingMatchRepository
from propulse.ports.postings import PostingReadRepository
from propulse.ports.resolution import ResolutionRepository

DECIDED_EVENT: Final = "offer.posting_match_decided"
WALK_FAILED_EVENT: Final = "offer.posting_match_walk_failed"
CAREERS_SOURCE: Final = "careers"
DRIVEN: Final[Hydration] = "driven"
MAX_PAYLOAD_TEXT: Final = 200
_NOT_FOUND: Final = "no Offer has this id or number: list them with `offer list`"

type OfferLookup = Callable[[UUID | int], Offer]
type RankReader = Callable[[CareersRun, Employer, ResolutionAttempt, int], StoredPostingRead | None]


def _ignore(offer: Offer) -> None:
    return None


def _ok_by_rank(
    reads: Iterable[StoredPostingRead], attempt: ResolutionAttempt
) -> Mapping[int, StoredPostingRead]:
    """The latest ``ok`` read of each candidate of ``attempt``, by rank (reads oldest first)."""
    return MappingProxyType(
        {
            read.rank: read
            for read in reads
            if read.run_key == attempt.run_key and read.read.status is ReadStatus.OK
        }
    )


class PostingMatches:
    """Derives the found posting of an Offer, and records Bruno's confirmation or rejection."""

    def __init__(  # noqa: PLR0913 - the service's whole wiring, bound once
        self,
        get: OfferLookup,
        offers: OfferRepository,
        resolutions: ResolutionRepository,
        reads: PostingReadRepository,
        decisions: PostingMatchRepository,
        *,
        registry: RegistryLike,
        fetcher: CareersFetcher,
        read_rank: RankReader,
        on_hydrated: Callable[[Offer], None] = _ignore,
    ) -> None:
        """Wire the service.

        Args:
            get: The Offer with an id or a number; raises ``OfferNotFound`` when none matches.
            offers: The Offer store, which a confirmation hydrates.
            resolutions: The resolution attempts and their candidates.
            reads: The posting reads.
            decisions: The match decisions, appended and read back.
            registry: The employer registry, or what reads it now (story 8.6a), to read a
                candidate with its employer's reader; an Offer whose company it no longer
                declares (an entry revoked or removed) has no proposal and goes back to the
                paste path.
            fetcher: Opens the careers run a rejection reads the next candidates through.
            read_rank: Reads one candidate of an attempt through a run, appends the read and
                emits it (the resolution stage's ``read_rank``).
            on_hydrated: Called with the Offer once confirmed, to score it again.
        """
        self._get = get
        self._offers = offers
        self._resolutions = resolutions
        self._reads = reads
        self._decisions = decisions
        self._registry = registry
        self._fetcher = fetcher
        self._read_rank = read_rank
        self._on_hydrated = on_hydrated
        self._lock = threading.Lock()

    # ------------------------------------------------------------------------------ reading
    def proposal(self, offer: Offer) -> PostingMatch | None:
        """The posting found for ``offer`` and awaiting Bruno's answer, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        found = self._proposal(offer)
        return None if found is None else found.view()

    def fetched_ids(self, offers: Iterable[Offer]) -> frozenset[UUID]:
        """The ids of those Offers that are ``fetched``, read in a few batched queries.

        Raises:
            StoreError: The store could not be read.
        """
        registry = registry_now(self._registry)
        thin = {
            offer.id: offer
            for offer in offers
            if offer.hydration == SNIPPET_ONLY and registry.employer_for(offer.company)
        }
        if not thin:
            return frozenset()
        attempts = self._resolutions.latest_for_offers(tuple(thin))
        if not attempts:
            return frozenset()
        decided = self._decisions.for_offers(tuple(attempts))
        reads: dict[UUID, list[StoredPostingRead]] = {}
        for read in self._reads.ok_for_offers(tuple(attempts)):
            reads.setdefault(read.offer_id, []).append(read)
        return frozenset(
            offer_id
            for offer_id, attempt in attempts.items()
            if current_proposal(
                thin[offer_id],
                attempt,
                decided.get(offer_id, ()),
                _ok_by_rank(reads.get(offer_id, ()), attempt),
            )
            is not None
        )

    def _proposal(self, offer: Offer) -> Proposal | None:
        if offer.hydration != SNIPPET_ONLY:
            return None
        if registry_now(self._registry).employer_for(offer.company) is None:
            return None  # no longer declared: back to the paste path
        attempt = self._resolutions.latest_for_offer(offer.id)
        if attempt is None:
            return None
        decided = self._decisions.for_offer(offer.id)
        candidate = next_undecided(attempt, decided)
        if candidate is None:
            return None
        read = self._reads.latest_ok_for(offer.id, attempt.run_key, candidate.rank)
        reads = {} if read is None else {candidate.rank: read}
        return current_proposal(offer, attempt, decided, reads)

    def _guarded(self, ref: UUID | int, read_id: UUID) -> tuple[Offer, Proposal]:
        """The Offer and its proposal, when ``read_id`` is still it.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferAlreadyHydrated: The Offer is no longer ``snippet_only``.
            PostingMatchChanged: ``read_id`` is not the Offer's current proposal.
        """
        offer = self._get(ref)
        if offer.hydration != SNIPPET_ONLY:
            raise OfferAlreadyHydrated(offer.display_no)
        proposal = self._proposal(offer)
        if proposal is None or proposal.read.id != read_id:
            raise PostingMatchChanged(offer.display_no)
        return offer, proposal

    # ----------------------------------------------------------------------------- deciding
    def confirm(self, ref: UUID | int, read_id: UUID) -> OfferHydration:
        """Confirm the posting ``read_id`` for the Offer ``ref``: it becomes ``driven``.

        Returns:
            The Offer as now stored, its previous hydration, and whether its Application was
            created.

        Raises:
            OfferNotFound: No Offer matches.
            OfferAlreadyHydrated: The Offer is no longer ``snippet_only``; nothing was written.
            PostingMatchChanged: ``read_id`` is not its proposal; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            offer, proposal = self._guarded(ref, read_id)
            description = proposal.read.read.description
            apply_url = proposal.read.read.apply_url
            if description is None or apply_url is None:  # an ok read always holds both
                raise PostingMatchChanged(offer.display_no)
            outcome = self._offers.hydrate(
                offer.id, description=description, apply_url=apply_url, hydration=DRIVEN
            )
            if outcome is None:  # removed meanwhile; Offers are never deleted today
                raise OfferNotFound(_NOT_FOUND)
            self._record(
                offer,
                decision_for(
                    offer.id, proposal.attempt, proposal.candidate, Decision.CONFIRMED, "bruno"
                ),
            )
        observability.emit(
            HYDRATED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=outcome.offer.id,
            input_hash=short_hash(description),
            status="hydrated",
            payload={
                "display_no": outcome.offer.display_no,
                "previous_hydration": outcome.previous,
                "hydration": outcome.offer.hydration,
                "apply_url_set": True,
                "application_created": outcome.application_created,
                "source": CAREERS_SOURCE,
            },
        )
        self._hand_over(outcome.offer)
        return outcome

    def reject(self, ref: UUID | int, read_id: UUID) -> PostingMatch | None:
        """Reject the posting ``read_id`` for the Offer ``ref``; propose the next one, if any.

        Returns:
            The new proposal, or ``None`` when no candidate is left with an ``ok`` read.

        Raises:
            OfferNotFound: No Offer matches.
            OfferAlreadyHydrated: The Offer is no longer ``snippet_only``; nothing was written.
            PostingMatchChanged: ``read_id`` is not its proposal; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            offer, proposal = self._guarded(ref, read_id)
            attempt = proposal.attempt
            self._record(
                offer,
                decision_for(offer.id, attempt, proposal.candidate, Decision.REJECTED, "bruno"),
            )
            made = self._decisions.for_offer(offer.id)  # the rejection included
            try:
                self._walk(offer, attempt, made, reject_run_key(attempt.run_key, read_id))
            except Exception as err:  # the rejection is stored: answer the pane as it stands
                observability.emit(
                    WALK_FAILED_EVENT,
                    component=Component.API,
                    level="error",
                    offer_id=offer.id,
                    status="failed",
                    payload=observability.describe_error(err),
                )
            return self.proposal(offer)

    def _walk(
        self,
        offer: Offer,
        attempt: ResolutionAttempt,
        made: tuple[NewMatchDecision, ...],
        run_key: str,
    ) -> None:
        """Read the remaining candidates in rank order until one reads ``ok`` or none is left.

        An ``unreachable`` read stops the walk with no decision; the overnight sweep retries it.
        """
        employer = registry_now(self._registry).employer_for(offer.company)
        with ExitStack() as stack:
            run: CareersRun | None = None
            while (candidate := next_undecided(attempt, made)) is not None:
                if self._reads.latest_ok_for(offer.id, attempt.run_key, candidate.rank) is not None:
                    return
                if employer is None:  # no longer declared: nothing may be read
                    return
                if run is None:
                    run = stack.enter_context(self._fetcher.run(run_key))
                stored = self._read_rank(run, employer, attempt, candidate.rank)
                if stored is None or stored.read.status in {ReadStatus.OK, ReadStatus.UNREACHABLE}:
                    return
                unreadable = decision_for(
                    offer.id, attempt, candidate, Decision.UNREADABLE, "system"
                )
                made = (*made, self._record(offer, unreadable))

    def _record(self, offer: Offer, decision: NewMatchDecision) -> NewMatchDecision:
        """Append ``decision`` and emit it."""
        stored = self._decisions.add(decision)
        _emit_decided(offer, decision.decision, decision.rank, decision.url, decision.actor)
        return stored

    def _hand_over(self, offer: Offer) -> None:
        try:
            self._on_hydrated(offer)
        except Exception as err:  # the Offer is stored: the confirmation must not see this
            observability.emit(
                ENQUEUE_FAILED_EVENT,
                component=Component.API,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )


def _emit_decided(
    offer: Offer, decision: Decision, rank: int, url: str, actor: DecisionActor
) -> None:
    observability.emit(
        DECIDED_EVENT,
        component=Component.API,
        actor=actor,
        offer_id=offer.id,
        status=decision.value,
        payload={
            "display_no": offer.display_no,
            "decision": decision.value,
            "rank": rank,
            "host": (host_of(url) or UNKNOWN_HOST)[:MAX_PAYLOAD_TEXT],
        },
    )
