"""A pasted apply URL proposes its employer, declared in one click (story 8.6b, ADR-0010).

:class:`UrlProposals` turns an apply URL Bruno pasted for an Offer into a registry entry he can
declare, and never sends anything to that URL's host before he does:

- :meth:`~UrlProposals.preview` derives the entry from the URL alone and the Offer's company
  (:func:`~propulse.domain.url_proposals.propose_from_url`): ``workday`` with host, tenant and
  site, otherwise ``generic`` with its host (or a public board). It reads the registry, never
  the network. A refused URL is :class:`~propulse.ports.errors.UrlNotProposable` with its own
  reason, naming only a job board, an ATS or a host that passed the floor; a company, host or
  board already declared is :class:`~propulse.ports.errors.EmployerAlreadyDeclared`. When the
  company was excluded ("Ne plus chercher") or its entry revoked ("Ne plus lire"), the view
  says that declaring reverses it.
- :meth:`~UrlProposals.accept` ("Déclarer et lire") derives it again against the registry read
  from the store, under the decision lock shared with the probed proposals, appends the
  ``accepted`` declaration (provenance ``url``, the Offer's posting as evidence) and invalidates
  the live registry, so the host joins the permitted set for the acceptance's own read. It
  queues that employer's offers, then reads the pasted posting at once through the reader of
  its kind (story 8.4c behaviour) and stores it as ``driven``; an Offer hydrated meanwhile is
  left as it is and counts as confirmed. Inside that run, before the read, the host's
  ``robots.txt`` is read and its sitemaps recorded (:class:`~.entry_sitemaps.FirstContact`).
  When the read fails, the entry stays declared and the Offer keeps the paste path.
- :meth:`~UrlProposals.observer_for` gives a later pasted URL's read on a ``generic`` entry
  with no sitemap yet the same first-contact recording.
- :meth:`~UrlProposals.propose_board`: a pasted public board URL, read for an undeclared
  company, also proposes declaring that board, with no extra request: a ``proposed`` probe row
  whose cause is ``pasted_url``, shown on the morning list like 8.6a's.

The audit names the company by keyed hash only (``employers.entry_accepted`` with provenance
``url`` and, when it applies, the decision it reverses; ``employers.url_board_proposed``).
"""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.careers_urls import url_host
from propulse.domain.components import Component
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer, OfferHydration
from propulse.domain.postings import PostingRead
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    MatchedPosting,
    MergedRegistry,
    NewDeclaration,
    NewProbe,
    ProbeOutcome,
    Provenance,
    StoredProbe,
    board_key,
    company_hash,
    company_key,
    entry_keys,
    excluded_companies,
    latest_probes,
    on_a_job_board,
)
from propulse.domain.run_keys import KEY_SEPARATOR
from propulse.domain.url_proposals import (
    PASTED_URL,
    URL_SIMILARITY,
    UrlProposal,
    board_from_url,
    propose_from_url,
    reversed_decision,
)
from propulse.domain.url_targets import UrlRefusal, UrlRefused
from propulse.pipeline.entry_sitemaps import FirstContact, HealthLog, RunHook, SitemapsFound
from propulse.ports.employer_registry import EmployerRegistryRepository
from propulse.ports.errors import EmployerAlreadyDeclared, EntryRefusedJobBoard, UrlNotProposable

ACCEPTED_EVENT: Final = "employers.entry_accepted"
BOARD_PROPOSED_EVENT: Final = "employers.url_board_proposed"
BOARD_PROPOSAL_FAILED_EVENT: Final = "employers.url_board_proposal_failed"
READ_FAILED_EVENT: Final = "employers.url_read_failed"
QUEUE_FAILED_EVENT: Final = "employers.resolution_queue_failed"
BOARD_MARKER: Final = "url_board"
SNIPPET_ONLY: Final = "snippet_only"
THIS_LINK: Final = "this link"

REFUSALS: Final = {
    UrlRefusal.TOO_LONG: "this link is too long to be an apply URL: nothing to declare",
    UrlRefusal.NOT_HTTPS: "this link is not an https link on port 443: nothing to declare",
    UrlRefusal.JOB_BOARD: "{named} is a job board ProPulse never reads: nothing to declare",
    UrlRefusal.HOST_NOT_PUBLIC: (
        "this link's host is not a public host name (an IP address, a local or reserved "
        "name): nothing to declare"
    ),
    UrlRefusal.ATS_API_NO_BOARD: (
        "{host} is a public job-board API, not an employer's site, and this link names no "
        "board: paste the posting's own link"
    ),
    UrlRefusal.BOARD_NO_JOB: "{host} names no posting in this link: paste the posting's own link",
    UrlRefusal.NO_READER: (
        "{host} is {named}, a job platform shared by many employers that ProPulse cannot read: "
        "paste the posting text"
    ),
    UrlRefusal.WORKDAY_IMPL: "{host} is a Workday test tenant: paste the live posting's link",
    UrlRefusal.WORKDAY_UNPARSED: (
        "{host} is Workday, but its tenant cannot be read from it: paste the posting's link "
        "on <tenant>.wd<N>.myworkdayjobs.com"
    ),
    UrlRefusal.WORKDAY_NO_SITE: (
        "{host} is Workday, but its career site cannot be read from this link: paste the "
        "posting's own link, /<site>/job/..."
    ),
    UrlRefusal.NO_COMPANY: "this Offer has no company name to declare",
}
"""What each refusal says to Bruno; ``declared`` is :class:`EmployerAlreadyDeclared`."""

type OfferLookup = Callable[[UUID | int], Offer]
type MergedSource = Callable[[], MergedRegistry]
type Requeue = Callable[[Callable[[str], bool]], int]
type Secret = Callable[[], bytes]
type ReadEntry = Callable[[UUID, Employer, str, RunHook], PostingRead]
"""Reads the posting at a URL with an entry's reader, the hook called first in the same run."""
type Observe = Callable[[UUID, str, RunHook], None]
"""Opens a run for a URL's host and calls the hook, reading no posting."""
type HydrateRead = Callable[[UUID, PostingRead, str], OfferHydration]
"""Stores a posting read on the Offer as ``driven``, with its apply URL."""


def _no_requeue(only: Callable[[str], bool]) -> int:
    return 0


def _nothing() -> None:
    return None


def _no_observe(offer_id: UUID, url: str, before: RunHook) -> None:
    return None


@dataclass(frozen=True)
class UrlProposalView:
    """What a pasted URL proposes, as the Brief shows it.

    Attributes:
        url: The URL with its host in IDNA ASCII.
        employer: The entry's name: the Offer's company.
        kind: ``workday`` or ``generic`` (or a board kind, which reads nothing more).
        host: The host the entry declares; the board's own host for a board.
        tenant: The Workday tenant.
        site: The Workday career site.
        board: The board slug.
        reads_now: Whether declaring it also reads this posting at once.
        reverses: ``excluded`` or ``revoked`` when declaring reverses that decision.
    """

    url: str
    employer: str
    kind: AtsKind
    host: str
    tenant: str | None
    site: str | None
    board: str | None
    reads_now: bool
    reverses: str | None = None


@dataclass(frozen=True)
class UrlAcceptance:
    """What a URL acceptance did.

    Attributes:
        entry: The ``accepted`` row.
        queued: How many of that employer's offers were queued for resolution at once.
        confirmed: The Offer as now stored, when its posting was read (or it was hydrated
            meanwhile).
        found: What the host's first contact recorded; ``None`` when it was not reached.
        reverses: The decision the acceptance reversed, if any.
    """

    entry: Declaration
    queued: int
    confirmed: OfferHydration | None
    found: SitemapsFound | None
    reverses: str | None = None


def _view(proposal: UrlProposal, reverses: str | None) -> UrlProposalView:
    target = proposal.target
    return UrlProposalView(
        url=proposal.url,
        employer=proposal.entry.name,
        kind=target.kind,
        host=target.host,
        tenant=target.tenant,
        site=target.site,
        board=target.board,
        reads_now=not target.is_board,
        reverses=reverses,
    )


def refusal_message(refused: UrlRefused) -> str:
    """What a refusal says to Bruno: a job board, an ATS or a checked host, never a raw token."""
    return REFUSALS[refused.reason].format(
        host=refused.host or THIS_LINK, named=refused.named or THIS_LINK
    )


def _proposal(url: str, company: str, registry: EmployerRegistry) -> UrlProposal:
    """The proposal, or the refusal raised.

    Raises:
        UrlNotProposable: The URL proposes no entry; the message names why.
        EmployerAlreadyDeclared: The company, the host or the board is declared.
    """
    proposal = propose_from_url(url, company, registry)
    if isinstance(proposal, UrlProposal):
        return proposal
    if proposal.reason is UrlRefusal.DECLARED:
        raise EmployerAlreadyDeclared(" ".join(company.split()) or proposal.host or THIS_LINK)
    raise UrlNotProposable(refusal_message(proposal))


class UrlProposals:
    """Proposes the entry a pasted URL names, and records Bruno's one-click declaration."""

    def __init__(  # noqa: PLR0913 - the service's whole wiring, bound once
        self,
        store: EmployerRegistryRepository,
        merged: MergedSource,
        strict: MergedSource,
        get: OfferLookup,
        *,
        secret: Secret,
        health: HealthLog,
        read: ReadEntry,
        hydrate: HydrateRead,
        observe: Observe = _no_observe,
        invalidate: Callable[[], None] = _nothing,
        requeue: Requeue = _no_requeue,
        lock: threading.Lock | None = None,
    ) -> None:
        """Wire the service.

        Args:
            store: The declarations, probes and recorded sitemaps.
            merged: The registry as it is now (cached), with its accepted entries.
            strict: The same, read from the store now; raises when it cannot be read.
            get: The Offer with an id or a number; raises ``OfferNotFound``.
            secret: The install's secret, for the audit's keyed company hashes.
            health: The careers health, where an entry's sitemap source is degraded.
            read: Reads the posting at a URL with an entry's reader, after the hook.
            hydrate: Stores a read on the Offer as ``driven``.
            observe: Records the host's first contact without reading a posting, for an Offer
                hydrated meanwhile.
            invalidate: Forgets the live registry's cache after a row is written.
            requeue: Runs the resolution sweep now for the companies given.
            lock: The decision lock shared with the probed proposals (story 8.6a), so one
                company is never declared twice; a lock of its own by default.
        """
        self._store = store
        self._merged = merged
        self._strict = strict
        self._get = get
        self._secret = secret
        self._read = read
        self._hydrate = hydrate
        self._observe = observe
        self._invalidate = invalidate
        self._requeue = requeue
        self._lock = lock or threading.Lock()
        self._contact = FirstContact(store, health, secret, invalidate)

    # ------------------------------------------------------------------------------ reading
    def preview(self, ref: UUID | int, url: str) -> UrlProposalView:
        """What the URL pasted for the Offer ``ref`` proposes; nothing is fetched or written.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            UrlNotProposable: The URL proposes no entry (a job board, by name).
            EmployerAlreadyDeclared: The company, the host or the board is declared.
            StoreError: The store could not be read.
        """
        offer = self._get(ref)
        proposal = _proposal(url, offer.company, self._merged().registry)
        return _view(proposal, reversed_decision(self._store.declarations(), offer.company))

    # ----------------------------------------------------------------------------- deciding
    def accept(self, ref: UUID | int, url: str) -> UrlAcceptance:
        """Declare the entry the URL proposes, and read the pasted posting at once.

        Raises:
            OfferNotFound: No Offer matches ``ref``; nothing was written.
            UrlNotProposable: The URL proposes no entry; nothing was written.
            EmployerAlreadyDeclared: The company, the host or the board is declared; nothing
                was written.
            EntryRefusedJobBoard: The entry points at a job board; nothing was written.
            StoreError: The store could not be read or written.
        """
        with self._lock:
            offer = self._get(ref)
            declared = self._strict().registry  # raises: never decided against the file alone
            proposal = _proposal(url, offer.company, declared)
            board = on_a_job_board(proposal.entry)
            if board is not None:
                raise EntryRefusedJobBoard(board)
            reverses = reversed_decision(self._store.declarations(), offer.company)
            declaration = self._store.add_declaration(
                NewDeclaration(
                    action=DeclarationAction.ACCEPTED,
                    provenance=Provenance.URL,
                    company=offer.company,
                    entry=proposal.entry,
                    evidence=(
                        MatchedPosting(
                            offer.id, offer.title, offer.location, proposal.url, URL_SIMILARITY
                        ),
                    ),
                )
            )
            self._invalidate()
        self._emit_accepted(declaration, reverses)
        queued = self._queue(proposal.entry)
        if proposal.target.is_board:  # read through its API already: nothing more is sent
            return UrlAcceptance(declaration, queued, None, None, reverses)
        found: list[SitemapsFound] = []
        confirmed = self._read_now(offer, declaration, proposal, found)
        return UrlAcceptance(declaration, queued, confirmed, found[0] if found else None, reverses)

    def _current(self, offer: Offer) -> Offer | None:
        try:
            return self._get(offer.id)
        except Exception:  # the Offer is read again only to tell whether it is hydrated
            return None

    def _read_now(
        self,
        offer: Offer,
        declaration: Declaration,
        proposal: UrlProposal,
        found: list[SitemapsFound],
    ) -> OfferHydration | None:
        """Read the pasted posting with the new entry's reader and store it as ``driven``.

        An Offer hydrated since it was shown is left as it is: its host's first contact is
        still recorded, and it counts as confirmed.
        """
        hook = self._contact.hook(declaration, found)
        current = self._current(offer) or offer
        if current.hydration != SNIPPET_ONLY:
            self._observe(offer.id, proposal.url, hook)
            return OfferHydration(
                offer=current, previous=current.hydration, application_created=False
            )
        try:
            read = self._read(offer.id, proposal.entry, proposal.url, hook)
            return self._hydrate(offer.id, read, read.apply_url or proposal.url)
        except Exception as err:  # declared already: the Offer keeps the paste path
            observability.emit(
                READ_FAILED_EVENT,
                component=Component.API,
                level="warning",
                actor="bruno",
                offer_id=offer.id,
                status="failed",
                payload={
                    "declaration_id": str(declaration.id),
                    **observability.describe_error(err),
                },
            )
            after = self._current(offer)
            if after is not None and after.hydration != SNIPPET_ONLY:  # hydrated meanwhile
                return OfferHydration(
                    offer=after, previous=after.hydration, application_created=False
                )
            return None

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

    # ------------------------------------------------------------------- first contact (8.6b)
    def observer_for(self, url: str) -> RunHook | None:
        """The first-contact recording for a pasted URL on a ``generic`` entry with no sitemap.

        Hosts are compared in IDNA ASCII. ``None`` when the URL's host is not such an entry's,
        accepted from a pasted URL.
        """
        host = url_host(url)
        if host is None:
            return None
        try:
            entries = self._merged().app_entries
        except Exception:  # the read goes on; nothing is recorded
            return None
        declaration = next(
            (
                d
                for d in entries
                if d.provenance is Provenance.URL
                and d.entry is not None
                and d.entry.kind is AtsKind.GENERIC
                and d.entry.host == host
                and not d.entry.sitemaps
            ),
            None,
        )
        return None if declaration is None else self._contact.hook(declaration, [])

    # -------------------------------------------------------------- a pasted board URL (8.6b)
    def propose_board(self, offer: Offer, url: str) -> StoredProbe | None:
        """Propose declaring the board a pasted URL was read from, for ``offer``'s company.

        No request is sent: the board was read already. Nothing is proposed when the company
        or the board is declared, the company excluded, or that board already proposed
        (pending, accepted or set aside) for it. It never raises: a failure is emitted, and
        the Offer is stored already.
        """
        try:
            return self._propose_board(offer, url)
        except Exception as err:  # the Offer is hydrated: the proposal is a convenience
            observability.emit(
                BOARD_PROPOSAL_FAILED_EVENT,
                component=Component.API,
                level="warning",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return None

    def _propose_board(self, offer: Offer, url: str) -> StoredProbe | None:
        with self._lock:
            proposal = board_from_url(url, offer.company, self._strict().registry)
            if proposal is None or proposal.entry.board is None:
                return None
            probe = NewProbe(
                company=offer.company,
                company_key=company_key(offer.company),
                kind=proposal.entry.kind,
                slug=proposal.entry.board,
                outcome=ProbeOutcome.PROPOSED,
                cause=PASTED_URL,
                matches=(
                    MatchedPosting(
                        offer.id, offer.title, offer.location, proposal.url, URL_SIMILARITY
                    ),
                ),
                run_key=short_hash(
                    KEY_SEPARATOR.join((BOARD_MARKER, str(offer.id), proposal.url, str(uuid7())))
                ),
            )
            if probe.company_key in excluded_companies(self._store.declarations()):
                return None
            latest = latest_probes(self._store.probes()).get(board_key(probe))
            if latest is not None and latest.outcome is ProbeOutcome.PROPOSED:
                return None  # proposed already, pending or decided
            stored = self._store.add_probe(probe)
        observability.emit(
            BOARD_PROPOSED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            status=ProbeOutcome.PROPOSED.value,
            payload={
                "probe_id": str(stored.id),
                "company": company_hash(offer.company, self._secret()),
                "kind": stored.kind.value,
            },
        )
        return stored

    def _emit_accepted(self, declaration: Declaration, reverses: str | None) -> None:
        entry = declaration.entry
        observability.emit(
            ACCEPTED_EVENT,
            component=Component.API,
            actor="bruno",
            status=declaration.action.value,
            payload={
                "declaration_id": str(declaration.id),
                "company": company_hash(declaration.company, self._secret()),
                **({"kind": entry.kind.value} if entry is not None else {}),
                "provenance": declaration.provenance.value,
                "from_brief": True,
                **({"reverses": reverses} if reverses else {}),
            },
        )
