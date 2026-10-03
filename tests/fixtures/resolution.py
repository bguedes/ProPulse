"""Fakes for resolution's tests (8.3b, 8.4a, 8.4b): a careers fetcher, the stores, a page."""

from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import UUID

from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.posting_match import MatchDecision, NewMatchDecision
from propulse.domain.postings import PostingRead, ReadStatus, StoredPostingRead
from propulse.domain.resolution import Candidate, NewResolutionAttempt, ResolutionAttempt
from tests.unit.adapters.careers.readers import FIXTURES, FakeRun

THALES_SITEMAP = "https://careers.thalesgroup.com/fr/fr/sitemap_index.xml"
THALES = Employer(
    name="Thales",
    aliases=("Thales", "Thales Group"),
    kind=AtsKind.PHENOM,
    sitemaps=(THALES_SITEMAP,),
)
THALES_POSTING = "https://careers.thalesgroup.com/fr/fr/job/R0281234/Architecte-IA"
REGISTRY = EmployerRegistry((THALES,))
THALES_PAGE = (FIXTURES / "postings" / "phenom_job.html").read_bytes()
"""The posting's page: a JSON-LD ``JobPosting`` whose ``url`` is the apply URL below."""
THALES_APPLY = f"{THALES_POSTING}/apply"
THALES_DESCRIPTION = (
    "Rejoignez l'équipe IA générative de Thales.\n\n"
    "Concevoir des architectures RAG\nAccompagner l'avant-vente"
)


def urlset(*urls: str) -> bytes:
    """A sitemap ``urlset`` listing ``urls``."""
    locs = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{locs}</urlset>'
    ).encode()


def thales_run() -> FakeRun:
    """A run whose Thales sitemap lists the matrix's posting and an unrelated one.

    The posting's page answers too, with its JSON-LD (story 8.4a).
    """
    return FakeRun(
        pages={
            THALES_SITEMAP: urlset(
                THALES_POSTING,
                "https://careers.thalesgroup.com/fr/fr/job/R0280001/Comptable-Fournisseurs",
            ),
            THALES_POSTING: THALES_PAGE,
        }
    )


@dataclass
class FakeFetcher:
    """A ``CareersFetcher`` handing out one scripted run; it records the run keys opened."""

    script: FakeRun = field(default_factory=FakeRun)
    keys: list[str] = field(default_factory=list)

    def permitted_hosts(self) -> frozenset[str]:
        return REGISTRY.permitted_hosts

    @contextmanager
    def run(self, run_key: str) -> Iterator[FakeRun]:
        self.keys.append(run_key)
        yield self.script


@dataclass
class MemoryResolutions:
    """An in-memory ``ResolutionRepository``."""

    attempts: list[ResolutionAttempt] = field(default_factory=list)

    def add_attempt(
        self, attempt: NewResolutionAttempt, candidates: tuple[Candidate, ...]
    ) -> ResolutionAttempt:
        if self.exists(attempt.run_key):
            raise AssertionError("run key stored twice")
        stored = ResolutionAttempt(
            offer_id=attempt.offer_id,
            run_key=attempt.run_key,
            input_hash=attempt.input_hash,
            employer=attempt.employer,
            status=attempt.status,
            cause=attempt.cause,
            postings_seen=attempt.postings_seen,
            created_at="2026-10-02T06:00:00.000Z",
            candidates=candidates,
        )
        self.attempts.append(stored)
        return stored

    def exists(self, run_key: str) -> bool:
        return any(attempt.run_key == run_key for attempt in self.attempts)

    def due(self, threshold: int, retry_before: str) -> list[UUID]:
        return []

    def latest_for_offer(self, offer_id: UUID) -> ResolutionAttempt | None:
        mine = [attempt for attempt in self.attempts if attempt.offer_id == offer_id]
        return mine[-1] if mine else None

    def latest_for_offers(self, offer_ids: Collection[UUID]) -> Mapping[UUID, ResolutionAttempt]:
        found = {offer_id: self.latest_for_offer(offer_id) for offer_id in offer_ids}
        return {key: value for key, value in found.items() if value is not None}


@dataclass
class MemoryPostingReads:
    """An in-memory ``PostingReadRepository``; ``read_at`` is set by the test."""

    reads: list[StoredPostingRead] = field(default_factory=list)
    read_at: str = "2026-10-02T06:00:00.000Z"

    def add(self, offer_id: UUID, run_key: str, rank: int, read: PostingRead) -> StoredPostingRead:
        stored = StoredPostingRead(offer_id, run_key, rank, read, self.read_at)
        self.reads.append(stored)
        return stored

    def latest_for(self, offer_id: UUID, run_key: str, rank: int) -> StoredPostingRead | None:
        mine = [
            r for r in self.reads if (r.offer_id, r.run_key, r.rank) == (offer_id, run_key, rank)
        ]
        return mine[-1] if mine else None

    def latest_ok_for(self, offer_id: UUID, run_key: str, rank: int) -> StoredPostingRead | None:
        mine = [
            r
            for r in self.reads
            if (r.offer_id, r.run_key, r.rank) == (offer_id, run_key, rank)
            and r.read.status is ReadStatus.OK
        ]
        return mine[-1] if mine else None

    def ok_for_offers(self, offer_ids: Collection[UUID]) -> list[StoredPostingRead]:
        return [r for r in self.reads if r.offer_id in offer_ids and r.read.status is ReadStatus.OK]


@dataclass
class MemoryPostingMatches:
    """An in-memory ``PostingMatchRepository``."""

    decisions: list[MatchDecision] = field(default_factory=list)

    def add(self, decision: NewMatchDecision) -> MatchDecision:
        stored = MatchDecision(
            offer_id=decision.offer_id,
            url=decision.url,
            rank=decision.rank,
            run_key=decision.run_key,
            decision=decision.decision,
            actor=decision.actor,
            decided_at="2026-10-03T07:00:00.000Z",
        )
        self.decisions.append(stored)
        return stored

    def for_offer(self, offer_id: UUID) -> tuple[MatchDecision, ...]:
        return tuple(d for d in self.decisions if d.offer_id == offer_id)

    def for_offers(self, offer_ids: Collection[UUID]) -> Mapping[UUID, tuple[MatchDecision, ...]]:
        found = {offer_id: self.for_offer(offer_id) for offer_id in offer_ids}
        return {key: value for key, value in found.items() if value}
