"""The employers Bruno targets, and the hosts the careers fetcher may read (ADR-0010, AD-5).

An :class:`Employer` is one registry entry: its name, the company aliases digests use, its ATS
kind and the identifiers that kind needs. The hosts are never written separately: they are
derived, by :func:`employer_hosts`, from the sitemap URLs and the Workday tenant host, and
:func:`permitted_hosts` adds the three public ATS API hosts. The AD-5 contract test pins that
derivation. Nothing here fetches. :meth:`EmployerRegistry.employer_for` matches a digest's
company against the aliases (story 8.3b).
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum, unique
from typing import Final

from propulse.domain.hashing import short_hash
from propulse.domain.hosts import host_of
from propulse.domain.resolution import normalise_name

GREENHOUSE_API_HOST: Final = "boards-api.greenhouse.io"
LEVER_API_HOST: Final = "api.lever.co"
ASHBY_API_HOST: Final = "api.ashbyhq.com"
ATS_API_HOSTS: Final = frozenset({GREENHOUSE_API_HOST, LEVER_API_HOST, ASHBY_API_HOST})
"""The documented public ATS APIs, permitted whatever the registry declares."""


@unique
class AtsKind(StrEnum):
    """Where and how an employer publishes its postings."""

    PHENOM = "phenom"
    WORKDAY = "workday"
    SUCCESSFACTORS = "successfactors"
    GENERIC = "generic"
    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"


SITEMAP_KINDS: Final = frozenset({AtsKind.PHENOM, AtsKind.SUCCESSFACTORS, AtsKind.GENERIC})
"""Kinds read through the sitemaps they declare."""
BOARD_KINDS: Final = frozenset({AtsKind.GREENHOUSE, AtsKind.LEVER, AtsKind.ASHBY})
"""Kinds read through a public ATS API, by board slug."""


@dataclass(frozen=True)
class Employer:
    """One registry entry.

    Attributes:
        name: The entry's name, unique in the registry.
        aliases: The company names as they appear in digests, at least one.
        kind: The ATS kind.
        sitemaps: The ``https://`` sitemap URLs (sitemap kinds); empty otherwise.
        host: The Workday tenant host (``workday``); ``None`` otherwise.
        tenant: The Workday tenant (``workday``); ``None`` otherwise.
        sites: The Workday career sites (``workday``); empty otherwise.
        board: The board slug (``greenhouse``, ``lever``, ``ashby``); ``None`` otherwise.
    """

    name: str
    aliases: tuple[str, ...]
    kind: AtsKind
    sitemaps: tuple[str, ...] = ()
    host: str | None = None
    tenant: str | None = None
    sites: tuple[str, ...] = ()
    board: str | None = None


@dataclass(frozen=True)
class EmployerRegistry:
    """The declared employers, in file order; empty when no registry file exists."""

    employers: tuple[Employer, ...] = ()

    @property
    def permitted_hosts(self) -> frozenset[str]:
        """:func:`permitted_hosts` of this registry."""
        return permitted_hosts(self.employers)

    def employer_for(self, company: str) -> Employer | None:
        """The first entry with an alias equal to ``company`` once both are normalised.

        Normalised by :func:`~propulse.domain.resolution.normalise_name`: NFKC, casefold,
        punctuation dropped, whitespace collapsed. A company that normalises to nothing
        matches no entry.

        Returns:
            The entry, or ``None`` when no alias matches.
        """
        wanted = normalise_name(company)
        if not wanted:
            return None
        for entry in self.employers:
            if any(normalise_name(alias) == wanted for alias in entry.aliases):
                return entry
        return None


EMPTY_REGISTRY: Final = EmployerRegistry()

type RegistrySource = Callable[[], EmployerRegistry]
"""Reads the registry as it is now: the file merged with the entries accepted in the app."""
type RegistryLike = EmployerRegistry | RegistrySource
"""A fixed registry, or what reads it now (story 8.6a)."""


def registry_now(registry: RegistryLike) -> EmployerRegistry:
    """``registry`` itself, or what its source reads now."""
    return registry if isinstance(registry, EmployerRegistry) else registry()


def entry_hash(entry: Employer) -> str:
    """A stable short hash of everything ``entry`` declares; it changes with any edit."""
    return short_hash(repr(entry))


def employer_hosts(entry: Employer) -> frozenset[str]:
    """The hosts ``entry`` adds: its sitemap URLs' hosts and its Workday tenant host.

    A Greenhouse, Lever or Ashby entry adds none: its API host is always permitted.
    """
    sitemap_hosts = frozenset(host for url in entry.sitemaps if (host := host_of(url)))
    tenant_host = frozenset({entry.host.casefold()}) if entry.host else frozenset()
    return sitemap_hosts | tenant_host


def permitted_hosts(registry: Iterable[Employer]) -> frozenset[str]:
    """Every host the careers fetcher may read: each entry's hosts plus :data:`ATS_API_HOSTS`."""
    derived = (host for entry in registry for host in employer_hosts(entry))
    return ATS_API_HOSTS | frozenset(derived)
