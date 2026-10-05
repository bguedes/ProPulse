"""Registry proposals, declared in one click (story 8.6a, ADR-0010 amended 2026-10-04).

:class:`RegistryProposals` answers what the morning list and an offer's pane show
(:meth:`RegistryProposals.state`): the pending proposals of companies still undeclared and not
excluded, one per company, each with its board, a link to it, and the postings it matched (an
offer whose match Bruno set aside is left out of them); the entries accepted in the app and the
offers they declare; and the accepted entries the file shadows. Reading it never fetches.

Every decision is one appended row, never an update, under one lock, and invalidates the live
registry's cache:

- :meth:`~RegistryProposals.accept` declares the proposed entry (provenance ``probe``, or
  ``url`` for a board proposed from a pasted URL, story 8.6b; the matched postings as
  evidence). It reads the registry from the store and raises when it cannot (a decision is
  never taken against the file alone), and refuses a proposal no longer pending
  (:class:`~propulse.ports.errors.ProposalNotPending`), an entry whose name, an alias or whose
  board is already declared (:class:`~propulse.ports.errors.EmployerAlreadyDeclared`) or on a
  job board (:class:`~propulse.ports.errors.EntryRefusedJobBoard`). That employer's offers are
  then queued for resolution at once, and only theirs are counted. From the morning list it
  confirms no match. From an offer's Brief (``offer`` given, decision 3 = A) it also reads that
  offer's matched posting with the new entry's reader and stores it as ``driven``: one click
  instead of two. An offer outside the evidence is refused
  (:class:`~propulse.ports.errors.OfferNotInEvidence`); when the read fails, the entry stays
  declared and the offer is left to resolution.
- :meth:`~RegistryProposals.reject` sets a proposed board aside for good ("Ce n'est pas elle");
  the company's other boards are proposed again only after a newer digest offer.
- :meth:`~RegistryProposals.reject_match` sets one offer's match aside ("Ce n'est pas cette
  annonce"), through the 8.4b match decisions: that posting is never proposed again for that
  offer, and the board stays proposable.
- :meth:`~RegistryProposals.exclude` stops searching a company ("Ne plus chercher cette
  entreprise"); a revocation implies it.
- :meth:`~RegistryProposals.revoke` ends an accepted entry ("Ne plus lire"): its hosts leave
  the permitted set at the next read and its offers go back to the paste path.

Each emits one audit entry (``employers.entry_accepted``, ``employers.entry_rejected``,
``employers.match_rejected``, ``employers.company_excluded``, ``employers.entry_revoked``)
naming the company by keyed hash only.
"""

import threading
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Final, Protocol
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.offers import Offer, OfferHydration
from propulse.domain.posting_match import (
    NEVER_AGAIN,
    Decision,
    MatchDecision,
    NewMatchDecision,
)
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    MatchedPosting,
    MergedRegistry,
    NewDeclaration,
    Provenance,
    StoredProbe,
    active_entries,
    board_label,
    board_url,
    company_hash,
    company_key,
    entry_board,
    entry_keys,
    offers_of,
    on_a_job_board,
    pending_probes,
    proposed_entry,
    registry_boards,
    registry_keys,
)
from propulse.domain.url_proposals import PASTED_URL
from propulse.ports.employer_registry import EmployerRegistryRepository
from propulse.ports.errors import (
    EmployerAlreadyDeclared,
    EntryNotActive,
    EntryRefusedJobBoard,
    OfferNotInEvidence,
    ProposalNotPending,
)

ACCEPTED_EVENT: Final = "employers.entry_accepted"
REJECTED_EVENT: Final = "employers.entry_rejected"
MATCH_REJECTED_EVENT: Final = "employers.match_rejected"
EXCLUDED_EVENT: Final = "employers.company_excluded"
REVOKED_EVENT: Final = "employers.entry_revoked"
CONFIRM_FAILED_EVENT: Final = "employers.brief_confirm_failed"
QUEUE_FAILED_EVENT: Final = "employers.resolution_queue_failed"
PROPOSAL_RANK: Final = 1
"""A proposal's matched posting is its offer's one candidate, ranked first."""

type OfferLookup = Callable[[UUID | int], Offer]
type OfferList = Callable[[], list[Offer]]
type MergedSource = Callable[[], MergedRegistry]
type Requeue = Callable[[Callable[[str], bool]], int]
"""Runs the resolution sweep now, narrowed to the companies accepted; answers how many queued."""
type Confirm = Callable[[UUID, Employer, str], OfferHydration]
"""Reads the posting at a URL with an entry's reader and stores it on the Offer as ``driven``."""
type Secret = Callable[[], bytes]


class MatchDecisions(Protocol):
    """The 8.4b match decisions (``ports.posting_matches.PostingMatchRepository``)."""

    def add(self, decision: NewMatchDecision) -> MatchDecision:
        """Append ``decision``."""
        ...

    def for_offers(self, offer_ids: Collection[UUID]) -> Mapping[UUID, tuple[MatchDecision, ...]]:
        """Each given Offer's decisions."""
        ...


def _no_requeue(only: Callable[[str], bool]) -> int:
    return 0


def _nothing() -> None:
    return None


@dataclass(frozen=True)
class ProposalView:
    """One pending proposal, as the morning list shows it.

    Attributes:
        id: The proposal (its probe's id).
        employer: The company, as its digest offers spell it.
        kind: The board's ATS kind.
        slug: The board slug.
        board: The board as Bruno would find it, ``jobs.lever.co/mistral``.
        board_url: The board's public page, a link for his browser.
        match: The best matched posting still standing.
        matches: Every matched offer still standing and its posting, best first.
        proposed_at: When the probe found it.
        provenance: ``probe`` (the overnight probe found it) or ``url`` (a board URL Bruno
            pasted for one of the company's offers, story 8.6b).
    """

    id: UUID
    employer: str
    kind: AtsKind
    slug: str
    board: str
    board_url: str | None
    match: MatchedPosting
    matches: tuple[MatchedPosting, ...]
    proposed_at: str
    provenance: Provenance = Provenance.PROBE


@dataclass(frozen=True)
class AppEntryView:
    """One entry declared in the app.

    Attributes:
        id: The ``accepted`` row.
        employer: The entry's name.
        kind: Its ATS kind.
        board: Its board as Bruno would find it, when it has one.
        host: The host it declares (a Workday tenant or a careers site), when it has one.
        provenance: ``probe`` or ``url``.
        accepted_at: When Bruno accepted it.
        offer_ids: The stored offers whose company it declares.
    """

    id: UUID
    employer: str
    kind: AtsKind
    board: str | None
    provenance: Provenance
    accepted_at: str
    offer_ids: tuple[UUID, ...]
    host: str | None = None


@dataclass(frozen=True)
class RegistryState:
    """What the morning list and an offer's pane show of the registry's proposals."""

    proposals: tuple[ProposalView, ...]
    accepted: tuple[AppEntryView, ...]
    shadowed: tuple[AppEntryView, ...]


@dataclass(frozen=True)
class Acceptance:
    """What an acceptance did.

    Attributes:
        entry: The ``accepted`` row.
        queued: How many of that employer's offers were queued for resolution at once.
        confirmed: The offer as now stored, when accepted from its Brief and its posting read.
    """

    entry: Declaration
    queued: int
    confirmed: OfferHydration | None


def _provenance(probe: StoredProbe) -> Provenance:
    """``url`` for a board proposed from a pasted URL (story 8.6b), ``probe`` otherwise."""
    return Provenance.URL if probe.cause == PASTED_URL else Provenance.PROBE


def _entry_view(declaration: Declaration, companies: list[tuple[UUID, str]]) -> AppEntryView:
    entry = declaration.entry
    if entry is None:  # an active entry always holds one
        raise ValueError("an accepted declaration holds its entry")
    return AppEntryView(
        id=declaration.id,
        employer=entry.name,
        kind=entry.kind,
        board=None if entry.board is None else board_label(entry.kind, entry.board),
        provenance=declaration.provenance,
        accepted_at=declaration.decided_at,
        offer_ids=offers_of(entry, companies),
        host=entry.host,
    )


class RegistryProposals:
    """Reads the proposals, and records Bruno's decisions on them."""

    def __init__(  # noqa: PLR0913 - the service's whole wiring, bound once
        self,
        store: EmployerRegistryRepository,
        merged: MergedSource,
        strict: MergedSource,
        offers: OfferList,
        get: OfferLookup,
        *,
        decisions: MatchDecisions,
        secret: Secret,
        invalidate: Callable[[], None] = _nothing,
        requeue: Requeue = _no_requeue,
        confirm: Confirm | None = None,
        lock: threading.Lock | None = None,
    ) -> None:
        """Wire the service.

        Args:
            store: The probes and declarations, appended and read back.
            merged: The registry as it is now (cached), with the accepted entries it shadows.
            strict: The same, read from the store now; raises when it cannot be read.
            offers: Every stored Offer, to name the offers an entry declares.
            get: The Offer with an id or a number; raises ``OfferNotFound``.
            decisions: The 8.4b match decisions, where an offer's match is set aside.
            secret: The install's secret, for the audit's keyed company hashes.
            invalidate: Forgets the live registry's cache after a declaration is written.
            requeue: Runs the resolution sweep now for the companies given.
            confirm: Reads a posting with an entry's reader and stores it as ``driven``;
                without it, an acceptance from the Brief confirms nothing.
            lock: The decision lock shared with the pasted URLs' proposals (story 8.6b), so
                one company is never declared twice; a lock of its own by default.
        """
        self._store = store
        self._merged = merged
        self._strict = strict
        self._offers = offers
        self._get = get
        self._decisions = decisions
        self._secret = secret
        self._invalidate = invalidate
        self._requeue = requeue
        self._confirm = confirm
        self._lock = lock or threading.Lock()

    # ------------------------------------------------------------------------------ reading
    def state(self) -> RegistryState:
        """The pending proposals, the entries accepted in the app and those shadowed.

        Raises:
            StoreError: The store could not be read.
        """
        merged = self._merged()
        declared = registry_keys(merged.registry)
        pending = [
            p
            for p in pending_probes(self._store.probes(), self._store.declarations())
            if p.company_key not in declared
        ]
        set_aside = self._set_aside({m.offer_id for p in pending for m in p.matches})
        seen: set[str] = set()
        proposals: list[ProposalView] = []
        for probe in pending:
            standing = tuple(m for m in probe.matches if (m.offer_id, m.url) not in set_aside)
            if not standing or probe.company_key in seen:
                continue
            seen.add(probe.company_key)
            proposals.append(
                ProposalView(
                    id=probe.id,
                    employer=" ".join(probe.company.split()),
                    kind=probe.kind,
                    slug=probe.slug,
                    board=board_label(probe.kind, probe.slug),
                    board_url=board_url(probe.kind, probe.slug),
                    match=standing[0],
                    matches=standing,
                    proposed_at=probe.probed_at,
                    provenance=_provenance(probe),
                )
            )
        companies = [(offer.id, offer.company) for offer in self._offers()]
        return RegistryState(
            proposals=tuple(proposals),
            accepted=tuple(_entry_view(d, companies) for d in merged.app_entries),
            shadowed=tuple(_entry_view(d, companies) for d in merged.shadowed),
        )

    def _set_aside(self, offer_ids: set[UUID]) -> frozenset[tuple[UUID, str]]:
        """The (offer, posting URL) pairs never proposed again for that offer (8.4b)."""
        if not offer_ids:
            return frozenset()
        made = self._decisions.for_offers(tuple(offer_ids))
        return frozenset(
            (offer_id, d.url)
            for offer_id, rows in made.items()
            for d in rows
            if d.decision in NEVER_AGAIN
        )

    def _pending(self, probe_id: UUID) -> StoredProbe:
        """The proposal ``probe_id``, when it is still pending.

        Raises:
            ProposalNotPending: It is unknown, not a proposal, already decided, or its company
                was excluded.
        """
        probe = self._store.probe(probe_id)
        if probe is None or not probe.matches:
            raise ProposalNotPending
        if all(p.id != probe_id for p in pending_probes((probe,), self._store.declarations())):
            raise ProposalNotPending
        return probe

    def _evidence_for(self, probe: StoredProbe, ref: UUID | int) -> tuple[Offer, MatchedPosting]:
        """The offer ``ref`` and the posting it matched on this proposal.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferNotInEvidence: The proposal matched no posting for it.
        """
        found = self._get(ref)
        match = next((m for m in probe.matches if m.offer_id == found.id), None)
        if match is None:
            raise OfferNotInEvidence(found.display_no)
        return found, match

    # ----------------------------------------------------------------------------- deciding
    def accept(self, probe_id: UUID, *, offer: UUID | int | None = None) -> Acceptance:
        """Declare the entry the proposal ``probe_id`` names.

        Args:
            probe_id: The proposal.
            offer: The Offer whose Brief it was accepted from, which it then confirms; ``None``
                from the morning list, which confirms nothing.

        Returns:
            The ``accepted`` row, how many of that employer's offers were queued, and the Offer
            as now stored when its posting was read and confirmed.

        Raises:
            ProposalNotPending: The proposal is not pending; nothing was written.
            OfferNotInEvidence: ``offer`` is not among its evidence; nothing was written.
            EmployerAlreadyDeclared: Its name, an alias or its board is declared; nothing was
                written.
            EntryRefusedJobBoard: It points at a job board; nothing was written.
            OfferNotFound: ``offer`` names no Offer; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            probe = self._pending(probe_id)
            entry = proposed_entry(probe)
            board = on_a_job_board(entry)
            if board is not None:
                raise EntryRefusedJobBoard(board)
            declared = self._strict().registry  # raises: never decided against the file alone
            entry_at = entry_board(entry)
            if entry_keys(entry) & registry_keys(declared) or (
                entry_at is not None and entry_at in registry_boards(declared)
            ):
                raise EmployerAlreadyDeclared(entry.name)
            chosen = None if offer is None else self._evidence_for(probe, offer)
            declaration = self._store.add_declaration(
                NewDeclaration(
                    action=DeclarationAction.ACCEPTED,
                    provenance=_provenance(probe),
                    company=probe.company,
                    entry=entry,
                    evidence=probe.matches,
                    probe_id=probe.id,
                )
            )
            self._invalidate()
        self._emit(ACCEPTED_EVENT, declaration, from_brief=chosen is not None)
        queued = self._queue(entry)
        confirmed = None if chosen is None else self._confirm_offer(chosen, entry)
        return Acceptance(declaration, queued, confirmed)

    def _queue(self, entry: Employer) -> int:
        keys = entry_keys(entry)
        try:
            return self._requeue(lambda company: company_key(company) in keys)
        except Exception as err:  # the entry is declared: the next sweep queues them
            observability.emit(
                QUEUE_FAILED_EVENT,
                component=Component.API,
                level="error",
                status="failed",
                payload=observability.describe_error(err),
            )
            return 0

    def _confirm_offer(
        self, chosen: tuple[Offer, MatchedPosting], entry: Employer
    ) -> OfferHydration | None:
        offer, match = chosen
        if self._confirm is None:
            return None
        try:
            return self._confirm(offer.id, entry, match.url)
        except Exception as err:  # declared already: the offer is left to resolution
            observability.emit(
                CONFIRM_FAILED_EVENT,
                component=Component.API,
                level="warning",
                actor="bruno",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return None

    def reject(self, probe_id: UUID) -> Declaration:
        """Set the proposed board ``probe_id`` aside: it is never proposed again.

        Raises:
            ProposalNotPending: The proposal is not pending; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            probe = self._pending(probe_id)
            declaration = self._store.add_declaration(
                NewDeclaration(
                    action=DeclarationAction.REJECTED,
                    provenance=_provenance(probe),
                    company=probe.company,
                    entry=proposed_entry(probe),
                    evidence=probe.matches,
                    probe_id=probe.id,
                )
            )
            self._invalidate()
        self._emit(REJECTED_EVENT, declaration)
        return declaration

    def reject_match(self, probe_id: UUID, offer: UUID | int) -> MatchDecision:
        """Set aside the posting the proposal matched for ``offer`` only; the board stays.

        Recorded as a 8.4b ``rejected`` match decision, so that posting is never proposed
        again for that offer, by a proposal or by resolution.

        Raises:
            ProposalNotPending: The proposal is not pending; nothing was written.
            OfferNotFound: ``offer`` names no Offer; nothing was written.
            OfferNotInEvidence: The proposal matched nothing for it; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            probe = self._pending(probe_id)
            found, match = self._evidence_for(probe, offer)
            stored = self._decisions.add(
                NewMatchDecision(
                    offer_id=found.id,
                    url=match.url,
                    rank=PROPOSAL_RANK,
                    run_key=probe.run_key,
                    decision=Decision.REJECTED,
                    actor="bruno",
                )
            )
        observability.emit(
            MATCH_REJECTED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=found.id,
            status=Decision.REJECTED.value,
            payload={
                "probe_id": str(probe.id),
                "company": company_hash(probe.company, self._secret()),
                "kind": probe.kind.value,
            },
        )
        return stored

    def exclude(self, probe_id: UUID) -> Declaration:
        """Never search the proposal's company again ("Ne plus chercher cette entreprise").

        Raises:
            ProposalNotPending: The proposal is not pending; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            probe = self._pending(probe_id)
            declaration = self._store.add_declaration(
                NewDeclaration(
                    action=DeclarationAction.EXCLUDED,
                    provenance=Provenance.PROBE,
                    company=probe.company,
                    evidence=probe.matches,
                    probe_id=probe.id,
                )
            )
            self._invalidate()
        self._emit(EXCLUDED_EVENT, declaration)
        return declaration

    def revoke(self, entry_id: UUID) -> Declaration:
        """End the accepted entry ``entry_id``; its company is never searched again.

        Raises:
            EntryNotActive: No active accepted entry has this id; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            active = next(
                (d for d in active_entries(self._store.declarations()) if d.id == entry_id), None
            )
            if active is None:
                raise EntryNotActive
            declaration = self._store.add_declaration(
                NewDeclaration(
                    action=DeclarationAction.REVOKED,
                    provenance=active.provenance,
                    company=active.company,
                    entry=active.entry,
                    probe_id=active.probe_id,
                    entry_id=active.id,
                )
            )
            self._invalidate()
        self._emit(REVOKED_EVENT, declaration)
        return declaration

    def _emit(self, event: str, declaration: Declaration, *, from_brief: bool = False) -> None:
        entry = declaration.entry
        observability.emit(
            event,
            component=Component.API,
            actor="bruno",
            status=declaration.action.value,
            payload={
                "declaration_id": str(declaration.id),
                "company": company_hash(declaration.company, self._secret()),
                **({"kind": entry.kind.value} if entry is not None else {}),
                "provenance": declaration.provenance.value,
                **({"probe_id": str(declaration.probe_id)} if declaration.probe_id else {}),
                **({"entry_id": str(declaration.entry_id)} if declaration.entry_id else {}),
                **({"from_brief": True} if from_brief else {}),
            },
        )
