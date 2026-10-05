"""Fakes for the registry proposals' tests (story 8.6a): the store, offers, a scripted fetcher."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.domain.registry_proposals import (
    Declaration,
    HostBackoff,
    NewDeclaration,
    NewProbe,
    StoredProbe,
)
from tests.unit.adapters.careers.readers import FakeRun

NOW = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)
"""The night the probe runs."""


def stamp(moment: datetime) -> str:
    """A store timestamp: UTC ISO-8601, milliseconds, a trailing ``Z``."""
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


@dataclass
class MemoryEmployerRegistry:
    """An in-memory ``EmployerRegistryRepository``; its clock is set by the test."""

    stored_probes: list[StoredProbe] = field(default_factory=list)
    stored_declarations: list[Declaration] = field(default_factory=list)
    stored_backoffs: list[HostBackoff] = field(default_factory=list)
    runs: list[tuple[str, str]] = field(default_factory=list)
    compactions: int = 0
    at: datetime = NOW
    fail: Exception | None = None
    """Raised by every read when set."""

    def add_probe(self, probe: NewProbe) -> StoredProbe:
        stored = StoredProbe(
            company=probe.company,
            company_key=probe.company_key,
            kind=probe.kind,
            slug=probe.slug,
            outcome=probe.outcome,
            cause=probe.cause,
            matches=probe.matches,
            run_key=probe.run_key,
            id=uuid7(),
            probed_at=stamp(self.at),
        )
        self.stored_probes.append(stored)
        return stored

    def probes(self) -> list[StoredProbe]:
        if self.fail is not None:
            raise self.fail
        return list(self.stored_probes)

    def probe(self, probe_id: UUID) -> StoredProbe | None:
        return next((p for p in self.stored_probes if p.id == probe_id), None)

    def add_declaration(self, declaration: NewDeclaration) -> Declaration:
        stored = Declaration(
            action=declaration.action,
            provenance=declaration.provenance,
            company=declaration.company,
            entry=declaration.entry,
            evidence=declaration.evidence,
            probe_id=declaration.probe_id,
            entry_id=declaration.entry_id,
            id=uuid7(),
            decided_at=stamp(self.at),
        )
        self.stored_declarations.append(stored)
        return stored

    def declarations(self) -> list[Declaration]:
        if self.fail is not None:
            raise self.fail
        return list(self.stored_declarations)

    def add_backoff(self, backoff: HostBackoff) -> None:
        self.stored_backoffs.append(backoff)

    def backoffs(self) -> dict[str, str]:
        return {backoff.host: backoff.until for backoff in self.stored_backoffs}

    def start_run(self, run_key: str) -> str:
        started = stamp(self.at)
        self.runs.append((run_key, started))
        return started

    def last_run_at(self) -> str | None:
        return max((started for _, started in self.runs), default=None)

    def compact_negative_probes(self) -> int:
        self.compactions += 1
        return 0


@dataclass
class ListedOffers:
    """An Offer store that only lists, for the probe."""

    offers: list[Offer] = field(default_factory=list)

    def list(self) -> list[Offer]:
        return list(self.offers)


def digest_offer(  # noqa: PLR0913 - an Offer's fields
    company: str,
    title: str,
    *,
    location: str | None = "Paris",
    number: int = 1,
    seen: datetime = NOW - timedelta(days=1),
    source: str = "linkedin",
) -> Offer:
    """A thin digest Offer of ``company``."""
    offer_id = UUID(int=number)
    return Offer(
        id=offer_id,
        display_no=number,
        source=source,
        native_id=str(number),
        title=title,
        company=company,
        location=location,
        listing_url=f"https://www.linkedin.com/jobs/view/{number}",
        snippet=f"{title} · {company}",
        fingerprint=f"{number:016d}",
        hydration="snippet_only",
        first_seen_at=stamp(seen),
    )


@dataclass
class ScriptedFetcher:
    """A ``CareersFetcher`` handing out one scripted run; it records the run keys opened."""

    script: FakeRun = field(default_factory=FakeRun)
    keys: list[str] = field(default_factory=list)

    def permitted_hosts(self) -> frozenset[str]:
        return frozenset()

    @contextmanager
    def run(self, run_key: str) -> Iterator[FakeRun]:
        self.keys.append(run_key)
        yield self.script
