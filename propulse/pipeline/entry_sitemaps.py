"""The first contact with a host accepted from a pasted URL: its sitemaps recorded (story 8.6b).

:class:`FirstContact` gives the hook a careers run calls before reading an entry's posting:
it asks the run for the host's ``robots.txt`` ``Sitemap:`` lines (the host's first contact in
that run), keeps those on the entry's own host and records them for the entry, append-only.

- An identical record is not written again, and observes nothing: only a change is recorded.
- A ``generic`` entry with no sitemap is ``degraded`` (``no_sitemap_in_robots``) in
  ``careers_health``; one that has some is ``ok``, which clears that notice.
- A ``robots.txt`` that could not be read (``robots_unavailable``) or that asks for a
  ``Crawl-delay`` longer than ProPulse waits (``robots_crawl_delay_too_long``) is ``degraded``
  with that cause, whatever the entry's kind, and nothing is recorded.

The hook never raises: a failure is emitted as ``employers.entry_sitemaps_failed`` and the read
goes on. Each record emits ``employers.entry_sitemaps``, the company by keyed hash only.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from propulse import observability
from propulse.domain.careers import (
    ROBOTS_CRAWL_DELAY_TOO_LONG,
    ROBOTS_UNAVAILABLE,
    HealthChange,
    HealthObservation,
    HealthSource,
    HealthStatus,
    RobotsSitemaps,
)
from propulse.domain.components import Component
from propulse.domain.employers import AtsKind, Employer
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.registry_proposals import Declaration, company_hash
from propulse.domain.run_keys import KEY_SEPARATOR
from propulse.domain.url_proposals import NO_SITEMAP_IN_ROBOTS, usable_sitemaps
from propulse.ports.careers import CareersRun
from propulse.ports.employer_registry import EmployerRegistryRepository

SITEMAPS_EVENT: Final = "employers.entry_sitemaps"
SITEMAPS_FAILED_EVENT: Final = "employers.entry_sitemaps_failed"
SITEMAPS_MARKER: Final = "entry_sitemaps"
ROBOTS_DEGRADED: Final = frozenset({ROBOTS_UNAVAILABLE, ROBOTS_CRAWL_DELAY_TOO_LONG})
"""The ``robots.txt`` causes that degrade an entry's sitemap source."""

type RunHook = Callable[[CareersRun], None]
type Secret = Callable[[], bytes]


class HealthLog(Protocol):
    """The careers health (``ports.careers_health.CareersHealthRepository``)."""

    def add(self, observation: HealthObservation) -> HealthChange:
        """Append ``observation``."""
        ...


@dataclass(frozen=True)
class SitemapsFound:
    """What the host's first contact found for the entry.

    Attributes:
        sitemaps: The ``Sitemap:`` URLs on the entry's host, as now recorded; ``None`` when its
            ``robots.txt`` was not read.
        degraded: Whether the entry's sitemap source is ``degraded``.
        cause: Why it is degraded, or why the ``robots.txt`` was not read.
        changed: Whether a new record was written.
    """

    sitemaps: tuple[str, ...] | None
    degraded: bool
    cause: str | None = None
    changed: bool = False


def _run_key(declaration: Declaration) -> str:
    return short_hash(KEY_SEPARATOR.join((SITEMAPS_MARKER, str(declaration.id), str(uuid7()))))


class FirstContact:
    """Records what an accepted host's ``robots.txt`` lists, in the run that reads it."""

    def __init__(
        self,
        store: EmployerRegistryRepository,
        health: HealthLog,
        secret: Secret,
        invalidate: Callable[[], None],
    ) -> None:
        """Bind the store, the careers health, the audit's secret and the registry's cache."""
        self._store = store
        self._health = health
        self._secret = secret
        self._invalidate = invalidate

    def hook(self, declaration: Declaration, found: list[SitemapsFound]) -> RunHook:
        """The hook a run calls before its read; what it found is appended to ``found``."""

        def record(run: CareersRun) -> None:
            entry = declaration.entry
            if entry is None or not entry.host:
                return
            try:
                result = self._record(declaration, entry, run.robots_sitemaps(entry.host))
            except Exception as err:  # the read goes on; the next paste records again
                observability.emit(
                    SITEMAPS_FAILED_EVENT,
                    component=Component.CAREERS,
                    level="warning",
                    status="failed",
                    payload={
                        "declaration_id": str(declaration.id),
                        **observability.describe_error(err),
                    },
                )
                return
            found.append(result)

        return record

    def _observe(self, entry: Employer, declaration: Declaration, cause: str | None) -> None:
        self._health.add(
            HealthObservation(
                employer=entry.name,
                source=HealthSource.SITEMAP,
                status=HealthStatus.OK if cause is None else HealthStatus.DEGRADED,
                cause=cause,
                run_key=_run_key(declaration),
            )
        )

    def _record(
        self, declaration: Declaration, entry: Employer, listed: RobotsSitemaps
    ) -> SitemapsFound:
        if not listed.read:
            degraded = listed.cause in ROBOTS_DEGRADED
            if degraded:
                self._observe(entry, declaration, listed.cause)
                self._emit(declaration, entry, listed, (), listed.cause)
            return SitemapsFound(None, degraded=degraded, cause=listed.cause)
        host = entry.host or ""
        kept = usable_sitemaps(host, listed.sitemaps)
        generic = entry.kind is AtsKind.GENERIC
        cause = NO_SITEMAP_IN_ROBOTS if generic and not kept else None
        if self._store.entry_sitemaps().get(declaration.id) == kept:
            return SitemapsFound(kept, degraded=cause is not None, cause=cause)
        self._store.add_entry_sitemaps(declaration.id, host, kept)
        self._invalidate()
        if generic:
            self._observe(entry, declaration, cause)
        self._emit(declaration, entry, listed, kept, cause)
        return SitemapsFound(kept, degraded=cause is not None, cause=cause, changed=True)

    def _emit(
        self,
        declaration: Declaration,
        entry: Employer,
        listed: RobotsSitemaps,
        kept: tuple[str, ...],
        cause: str | None,
    ) -> None:
        observability.emit(
            SITEMAPS_EVENT,
            component=Component.CAREERS,
            level="info" if cause is None else "warning",
            status="recorded" if cause is None else "degraded",
            payload={
                "declaration_id": str(declaration.id),
                "company": company_hash(declaration.company, self._secret()),
                "kind": entry.kind.value,
                "listed": len(listed.sitemaps),
                "recorded": len(kept),
                **({"cause": cause} if cause else {}),
            },
        )
