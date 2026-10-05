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

Story 9.3 (ADR-0010 as amended 2026-10-05):

- :meth:`PostingMatches.auto_confirm` runs after a resolution read an Offer's candidates. With a
  :class:`~propulse.domain.clear_match.ClearMatchRule` (none when ``auto_confirm`` is off in
  ``careers.toml``), a ``snippet_only`` Offer whose proposal is its attempt's top candidate, for
  which no rejection was ever stored, and which :func:`~propulse.domain.clear_match.clear_match`
  finds clear, is confirmed automatically through the same path as Bruno's confirmation:
  ``driven``, a ``confirmed`` decision with actor ``system`` and reason ``clear_match``,
  ``offer.hydrated`` (actor ``system``) and the hand-over to be scored again. Its
  ``offer.posting_match_decided`` adds the reason, the similarity and the margin per mille, the
  location verdict, the veto and the content support. A paste stored meanwhile wins: nothing is
  overwritten. It never raises: a failure is emitted as ``offer.auto_confirm_failed``.
- Every confirmation and every take-back is written with its decision in one unit of work
  (:class:`~propulse.ports.posting_matches.MatchHydrationRepository`), each a compare-and-set on
  the Offer's hydration.
- :meth:`PostingMatches.auto_match` and :meth:`PostingMatches.auto_confirmed_ids` say which
  ``driven`` Offers hold a clear match still standing, from their latest decision
  (:func:`~propulse.pipeline.match_writes.standing_auto_matches`).
- :meth:`PostingMatches.reject` with ``automatic`` is ``Ce n'est pas elle``: it is refused with
  :class:`~propulse.ports.errors.MatchKeptSubmitted` once the Application is marked submitted;
  otherwise, in one unit, the Offer is made ``snippet_only`` again (only while it still holds
  that text), a ``rejected`` decision (actor ``bruno``, reason ``overrides_clear_match``) is
  appended and the Application records ``posting_rejected`` back to ``identified``;
  ``offer.hydration_reverted`` is emitted (the cleared text's hash only), the walk above
  proposes the next candidate, and the Offer is always handed over to be scored again once the
  revert is stored. Its package can no longer be copied or pre-filled, and the Score of the
  posting's text no longer shows: all of them are keyed by the Offer's text. A plain rejection
  of a proposal that confirmed itself meanwhile is refused (``posting_match_changed``: read the
  Offer again); a confirmation of it succeeds, its intent met.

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
from propulse.domain.applications import Application
from propulse.domain.clear_match import ClearMatchRule, ClearMatchVerdict, clear_match
from propulse.domain.components import Component
from propulse.domain.employers import Employer, RegistryLike, registry_now
from propulse.domain.hashing import short_hash
from propulse.domain.hosts import host_of
from propulse.domain.offers import AutoMatch, Hydration, Offer, OfferHydration, PostingMatch
from propulse.domain.posting_match import (
    SNIPPET_ONLY,
    UNKNOWN_HOST,
    Decision,
    DecisionActor,
    MatchReason,
    NewMatchDecision,
    Proposal,
    current_proposal,
    decision_for,
    ever_rejected,
    next_undecided,
    reject_run_key,
)
from propulse.domain.postings import ReadStatus, StoredPostingRead
from propulse.domain.prefill import is_submitted
from propulse.domain.resolution import ResolutionAttempt
from propulse.pipeline.manual_offer import ENQUEUE_FAILED_EVENT, HYDRATED_EVENT
from propulse.pipeline.match_writes import SeparateMatchWrites, standing_auto_matches
from propulse.ports.careers import CareersFetcher, CareersRun
from propulse.ports.errors import (
    MatchKeptSubmitted,
    OfferAlreadyHydrated,
    PostingMatchChanged,
)
from propulse.ports.offers import MatchOfferRepository
from propulse.ports.posting_matches import MatchHydrationRepository, PostingMatchRepository
from propulse.ports.postings import PostingReadRepository
from propulse.ports.resolution import ResolutionRepository

DECIDED_EVENT: Final = "offer.posting_match_decided"
WALK_FAILED_EVENT: Final = "offer.posting_match_walk_failed"
AUTO_CONFIRM_FAILED_EVENT: Final = "offer.auto_confirm_failed"
REVERTED_EVENT: Final = "offer.hydration_reverted"
CAREERS_SOURCE: Final = "careers"
DRIVEN: Final[Hydration] = "driven"
MAX_PAYLOAD_TEXT: Final = 200
_NOT_FOUND: Final = "no Offer has this id or number: list them with `offer list`"

type OfferLookup = Callable[[UUID | int], Offer]
type RankReader = Callable[[CareersRun, Employer, ResolutionAttempt, int], StoredPostingRead | None]
type ApplicationLookup = Callable[[UUID], Application | None]
type Evidence = Mapping[str, str | int | bool | None]


def _ignore(offer: Offer) -> None:
    return None


def _no_application(offer_id: UUID) -> Application | None:
    return None


def _evidence(verdict: ClearMatchVerdict) -> Evidence:
    """What the audit keeps of a clear match: its reason and numbers, never a text."""
    return {
        "reason": MatchReason.CLEAR_MATCH.value,
        "similarity": verdict.similarity,
        "margin": verdict.margin,
        "location": verdict.location.value,
        "vetoed": verdict.vetoed,
        "support": verdict.support.value,
    }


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
        offers: MatchOfferRepository,
        resolutions: ResolutionRepository,
        reads: PostingReadRepository,
        decisions: PostingMatchRepository,
        *,
        registry: RegistryLike,
        fetcher: CareersFetcher,
        read_rank: RankReader,
        on_hydrated: Callable[[Offer], None] = _ignore,
        rule: ClearMatchRule | None = None,
        application: ApplicationLookup = _no_application,
        hydrations: MatchHydrationRepository | None = None,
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
            on_hydrated: Called with the Offer once confirmed, or once a clear match is
                rejected, to score it again.
            rule: The clear-match thresholds (story 9.3); ``None`` confirms nothing by itself.
            application: The Offer's Application, to keep a submitted one's posting.
            hydrations: Writes a decision with the text it decides, in one unit; by default
                the two stores one after the other, a failure compensated.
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
        self._rule = rule
        self._application = application
        self._hydrations = (
            SeparateMatchWrites(offers, decisions) if hydrations is None else hydrations
        )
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

        A confirmation of a proposal that confirmed itself meanwhile answers the Offer as it
        stands: its intent is met, nothing is written.

        Raises:
            OfferNotFound: No Offer matches.
            OfferAlreadyHydrated: The Offer is no longer ``snippet_only``; nothing was written.
            PostingMatchChanged: ``read_id`` is not its proposal; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            offer = self._get(ref)
            standing = self._standing(offer)
            if standing is not None and standing.read.id == read_id:
                return OfferHydration(offer=offer, previous=DRIVEN, application_created=False)
            offer, proposal = self._guarded(ref, read_id)
            outcome = self._drive(offer, proposal, None)
        self._announce(outcome, proposal, "bruno")
        return outcome

    def _drive(
        self, offer: Offer, proposal: Proposal, verdict: ClearMatchVerdict | None
    ) -> OfferHydration:
        """Store the proposal's text as ``driven`` with its confirmation, in one unit.

        ``verdict`` is the clear match found automatically (actor ``system``), or ``None`` for
        Bruno's own confirmation.

        Raises:
            OfferAlreadyHydrated: The Offer was hydrated meanwhile; nothing was written.
        """
        description = proposal.read.read.description
        apply_url = proposal.read.read.apply_url
        if description is None or apply_url is None:  # an ok read always holds both
            raise PostingMatchChanged(offer.display_no)
        actor: DecisionActor = "bruno" if verdict is None else "system"
        reason = None if verdict is None else MatchReason.CLEAR_MATCH
        confirmed = decision_for(
            offer.id, proposal.attempt, proposal.candidate, Decision.CONFIRMED, actor, reason
        )
        outcome = self._hydrations.confirm(confirmed, description=description, apply_url=apply_url)
        if outcome is None:  # pasted (or removed) meanwhile: a paste is never overwritten
            raise OfferAlreadyHydrated(offer.display_no)
        _emit_decided(offer, confirmed, {} if verdict is None else _evidence(verdict))
        return outcome

    def _announce(self, outcome: OfferHydration, proposal: Proposal, actor: DecisionActor) -> None:
        """Emit ``offer.hydrated`` (the text's hash only), then hand the Offer over."""
        observability.emit(
            HYDRATED_EVENT,
            component=Component.API if actor == "bruno" else Component.CAREERS,
            actor=actor,
            offer_id=outcome.offer.id,
            input_hash=short_hash(proposal.read.read.description or ""),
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

    # ------------------------------------------------------------------ a clear match (9.3)
    def auto_confirm(self, offer: Offer) -> bool:
        """Confirm ``offer``'s proposal by itself when it is a clear match; never raises.

        Returns:
            Whether it was confirmed; ``False`` when the rule is off or does not hold, or on a
            failure, emitted as ``offer.auto_confirm_failed``.
        """
        rule = self._rule
        if rule is None:
            return False
        try:
            with self._lock:
                found = self._clear_proposal(offer.id, rule)
                if found is None:
                    return False
                current, proposal, verdict = found
                outcome = self._drive(current, proposal, verdict)
        except OfferAlreadyHydrated:  # a paste won the race: nothing to confirm
            return False
        except Exception as err:  # the resolution must outlive one Offer
            observability.emit(
                AUTO_CONFIRM_FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return False
        self._announce(outcome, proposal, "system")
        return True

    def _clear_proposal(
        self, offer_id: UUID, rule: ClearMatchRule
    ) -> tuple[Offer, Proposal, ClearMatchVerdict] | None:
        """The Offer, its proposal and the verdict, when that proposal confirms itself."""
        offer = self._offers.get(offer_id)
        if offer is None or offer.hydration != SNIPPET_ONLY:
            return None
        proposal = self._proposal(offer)
        if proposal is None:
            return None
        top = min(candidate.rank for candidate in proposal.attempt.candidates)
        if proposal.candidate.rank != top or ever_rejected(self._decisions.for_offer(offer.id)):
            return None
        verdict = clear_match(proposal.attempt.candidates, offer, proposal.read.read, rule)
        return (offer, proposal, verdict) if verdict.clear else None

    def auto_match(self, offer: Offer) -> AutoMatch | None:
        """The clear match confirmed automatically for ``offer``, while it stands.

        Raises:
            StoreError: The store could not be read.
        """
        found = self._standing(offer)
        if found is None:
            return None
        application = self._application(offer.id)
        submitted = application is not None and is_submitted(application.status)
        view = found.view()
        return AutoMatch(**view.model_dump(), url=found.candidate.url, rejectable=not submitted)

    def auto_confirmed_ids(self, offers: Iterable[Offer]) -> frozenset[UUID]:
        """The ids of those Offers whose clear match still stands, in a few batched queries.

        Raises:
            StoreError: The store could not be read.
        """
        return frozenset(
            standing_auto_matches(offers, self._decisions, self._resolutions, self._reads)
        )

    def _standing(self, offer: Offer) -> Proposal | None:
        """``offer``'s standing clear match, or ``None``."""
        return standing_auto_matches((offer,), self._decisions, self._resolutions, self._reads).get(
            offer.id
        )

    def reject(
        self, ref: UUID | int, read_id: UUID, *, automatic: bool = False
    ) -> PostingMatch | None:
        """Reject the posting ``read_id`` for the Offer ``ref``; propose the next one, if any.

        Args:
            ref: The Offer's id or number.
            read_id: The read Bruno saw: the Offer's proposal, or, with ``automatic``, the
                posting that confirmed itself (story 9.3).
            automatic: Bruno answered the posting confirmed automatically (``Ce n'est pas
                elle``), not a proposal.

        Returns:
            The new proposal, or ``None`` when no candidate is left with an ``ok`` read.

        Raises:
            OfferNotFound: No Offer matches.
            OfferAlreadyHydrated: The Offer holds its text and no standing clear match; nothing
                was written.
            PostingMatchChanged: ``read_id`` is not what Bruno answered any more, a proposal
                that confirmed itself meanwhile included; nothing was written.
            MatchKeptSubmitted: Its clear match is kept: the Application is marked submitted.
            StoreError: The store could not be read or written.
        """
        reverted: Offer | None = None
        try:
            with self._lock:
                offer = self._get(ref)
                if automatic:
                    offer, proposal = self._overridden(offer, read_id)
                    reverted = offer
                else:
                    offer, proposal = self._unconfirmed(ref, offer, read_id)
                    rejected = decision_for(
                        offer.id, proposal.attempt, proposal.candidate, Decision.REJECTED, "bruno"
                    )
                    self._record(offer, rejected)
                attempt = self._resolutions.latest_for_offer(offer.id) or proposal.attempt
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
        finally:
            if reverted is not None:
                self._hand_over(reverted)  # scored again on its snippet, whatever followed

    def _unconfirmed(self, ref: UUID | int, offer: Offer, read_id: UUID) -> tuple[Offer, Proposal]:
        """The Offer and its proposal for a plain rejection.

        Raises:
            PostingMatchChanged: The proposal confirmed itself meanwhile: read the Offer again.
            OfferAlreadyHydrated: The Offer holds its text otherwise.
        """
        if offer.hydration == DRIVEN:
            standing = self._standing(offer)
            if standing is not None and standing.read.id == read_id:
                raise PostingMatchChanged(offer.display_no)
        return self._guarded(ref, read_id)

    def _overridden(self, offer: Offer, read_id: UUID) -> tuple[Offer, Proposal]:
        """Take back the clear match ``read_id`` of a ``driven`` Offer, in one unit.

        Raises:
            OfferAlreadyHydrated: It holds its text and no standing clear match (Bruno
                confirmed it, or its text was read meanwhile); nothing was written.
            PostingMatchChanged: ``read_id`` is not its standing clear match, or the Offer is
                no longer ``driven``; nothing was written.
            MatchKeptSubmitted: Its Application is marked submitted; nothing was written.
        """
        if offer.hydration != DRIVEN:
            raise PostingMatchChanged(offer.display_no)
        found = self._standing(offer)
        if found is None:
            raise OfferAlreadyHydrated(offer.display_no)
        if found.read.id != read_id:
            raise PostingMatchChanged(offer.display_no)
        application = self._application(offer.id)
        if application is not None and is_submitted(application.status):
            raise MatchKeptSubmitted(offer.display_no)
        rejected = decision_for(
            offer.id,
            found.attempt,
            found.candidate,
            Decision.REJECTED,
            "bruno",
            MatchReason.OVERRIDES_CLEAR_MATCH,
        )
        description = found.read.read.description or ""
        outcome = self._hydrations.revert(rejected, description=description)
        if outcome is None:  # its text changed meanwhile
            raise PostingMatchChanged(offer.display_no)
        _emit_decided(outcome.offer, rejected, {"reason": MatchReason.OVERRIDES_CLEAR_MATCH.value})
        observability.emit(
            REVERTED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            input_hash=short_hash(description),
            status="reverted",
            payload={
                "display_no": offer.display_no,
                "previous_hydration": DRIVEN,
                "hydration": outcome.offer.hydration,
                "application_status": (
                    None if outcome.application_status is None else outcome.application_status.value
                ),
            },
        )
        return outcome.offer, found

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

    def _record(
        self, offer: Offer, decision: NewMatchDecision, evidence: Evidence | None = None
    ) -> NewMatchDecision:
        """Append ``decision`` and emit it, with ``evidence`` when given."""
        stored = self._decisions.add(decision)
        _emit_decided(offer, decision, evidence or {})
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


def _emit_decided(offer: Offer, decision: NewMatchDecision, evidence: Evidence) -> None:
    automatic = decision.reason is MatchReason.CLEAR_MATCH
    observability.emit(
        DECIDED_EVENT,
        component=Component.CAREERS if automatic else Component.API,
        actor=decision.actor,
        offer_id=offer.id,
        status=decision.decision.value,
        payload={
            "display_no": offer.display_no,
            "decision": decision.decision.value,
            "rank": decision.rank,
            "host": (host_of(decision.url) or UNKNOWN_HOST)[:MAX_PAYLOAD_TEXT],
            **evidence,
        },
    )
