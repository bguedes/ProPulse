"""A pasted apply URL proposes its employer (story 8.6b, ADR-0010 amended 2026-10-04).

When Bruno pastes an apply URL whose host no registry entry declares, ProPulse proposes an entry
derived from the URL alone, and sends nothing to that host before he accepts it.
:func:`~propulse.domain.url_targets.classify_url` reads what the URL would declare (a
``workday`` target, a ``generic`` one, or a public board), or refuses it with its own reason.
:func:`propose_from_url` adds the Offer's company as the entry's name and alias, and refuses a
company, a host or a board the registry already declares (on a shared Workday host, a tenant
already declared there).

A pasted public Greenhouse, Lever or Ashby board URL is read through its ATS's documented API
whether or not it is declared (story 8.4c); :func:`board_from_url` names the board it would
declare for the Offer's company, so its later digest offers resolve, without any request.

After acceptance, the host's ``robots.txt`` is read on first contact and its ``Sitemap:`` lines
are recorded for the entry: :func:`usable_sitemaps` keeps those on the entry's own host only
(compared in IDNA ASCII), so a recorded sitemap never adds a host Bruno did not accept;
:func:`with_recorded_sitemaps` gives a ``generic`` entry the latest it recorded.
:func:`accepted_hosts` lists the hosts of the entries accepted in the app, revoked ones
included, for the ToS-drift checklist. Nothing here fetches anything.
"""

import dataclasses
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from propulse.domain.careers_urls import url_host
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry, employer_hosts
from propulse.domain.job_boards import job_board_of
from propulse.domain.registry_proposals import (
    Declaration,
    DeclarationAction,
    Provenance,
    company_key,
    registry_boards,
    registry_keys,
)
from propulse.domain.url_targets import (
    MAX_URL_LENGTH,
    UrlRefusal,
    UrlRefused,
    UrlTarget,
    classify_url,
)

NO_SITEMAP_IN_ROBOTS: Final = "no_sitemap_in_robots"
"""A ``generic`` entry accepted from a URL whose ``robots.txt`` lists no sitemap on its host."""
MAX_SITEMAPS: Final = 10
"""The most ``Sitemap:`` lines recorded for one entry."""
URL_SIMILARITY: Final = 1000
"""Bruno chose the URL: its posting is the Offer's, at full similarity."""
PASTED_URL: Final = "pasted_url"
"""The cause a board proposal derived from a pasted URL carries, telling it from a probe's."""


@dataclass(frozen=True)
class UrlProposal:
    """An entry a pasted URL proposes, for the Offer's company.

    Attributes:
        url: The URL with its host in IDNA ASCII: what is stored and read.
        target: What it declares.
        entry: The registry entry accepting it declares, named after the company.
    """

    url: str
    target: UrlTarget
    entry: Employer


REVERSES_EXCLUSION: Final = "excluded"
"""Accepting reverses "Ne plus chercher cette entreprise"."""
REVERSES_REVOCATION: Final = "revoked"
"""Accepting reverses "Ne plus lire"."""


def reversed_decision(declarations: Iterable[Declaration], company: str) -> str | None:
    """What declaring ``company`` now would reverse: its latest exclusion or revocation.

    ``excluded`` or ``revoked`` when that is the company's latest decision of the three
    (accepted, excluded, revoked); ``None`` otherwise.
    """
    key = company_key(company)
    latest: DeclarationAction | None = None
    for declaration in declarations:
        if declaration.company_key == key and declaration.action in {
            DeclarationAction.ACCEPTED,
            DeclarationAction.EXCLUDED,
            DeclarationAction.REVOKED,
        }:
            latest = declaration.action
    if latest is DeclarationAction.EXCLUDED:
        return REVERSES_EXCLUSION
    if latest is DeclarationAction.REVOKED:
        return REVERSES_REVOCATION
    return None


@dataclass(frozen=True)
class AcceptedHost:
    """A host of an entry accepted in the app, for the ToS-drift checklist.

    Attributes:
        host: The host.
        employer: The entry's name.
        kind: Its ATS kind.
        provenance: ``probe`` or ``url``.
        accepted_at: When Bruno accepted it (a store timestamp).
        revoked_at: When he revoked it, if he did.
    """

    host: str
    employer: str
    kind: AtsKind
    provenance: Provenance
    accepted_at: str
    revoked_at: str | None = None


def entry_name(company: str) -> str:
    """The name an entry takes from a company: its words, single-spaced."""
    return " ".join(company.split())


def _entry(target: UrlTarget, name: str) -> Employer:
    if target.board is not None:
        return Employer(name=name, aliases=(name,), kind=target.kind, board=target.board)
    if target.kind is AtsKind.WORKDAY:
        return Employer(
            name=name,
            aliases=(name,),
            kind=AtsKind.WORKDAY,
            host=target.host,
            tenant=target.tenant,
            sites=() if target.site is None else (target.site,),
        )
    return Employer(name=name, aliases=(name,), kind=AtsKind.GENERIC, host=target.host)


def registry_hosts(registry: EmployerRegistry) -> frozenset[str]:
    """Every host the registry's entries declare, the public ATS API hosts left out."""
    return frozenset(host for entry in registry.employers for host in employer_hosts(entry))


def _declared(target: UrlTarget, name: str, registry: EmployerRegistry) -> bool:
    if company_key(name) in registry_keys(registry):
        return True
    if target.board is not None:
        return (target.kind, target.board.casefold()) in registry_boards(registry)
    return target.host in registry_hosts(registry)


def propose_from_url(
    url: str, company: str, registry: EmployerRegistry
) -> UrlProposal | UrlRefused:
    """The entry a pasted URL proposes for the Offer's ``company``, or why it proposes none.

    Args:
        url: The apply URL as Bruno pasted it.
        company: The Offer's company: the entry's name and its one alias.
        registry: The registry as it is now (the file and the entries accepted in the app).

    Returns:
        The proposal (``workday``, ``generic``, or a board); or the refusal of
        :func:`~propulse.domain.url_targets.classify_url`, ``no_company``, or ``declared`` when
        the company, the host or the board is already declared.
    """
    target = classify_url(url)
    if isinstance(target, UrlRefused):
        return target
    name = entry_name(company)
    if not company_key(name):
        return UrlRefused(UrlRefusal.NO_COMPANY, target.host)
    if _declared(target, name, registry):
        return UrlRefused(UrlRefusal.DECLARED, target.host)
    return UrlProposal(url=target.url, target=target, entry=_entry(target, name))


def board_from_url(url: str, company: str, registry: EmployerRegistry) -> UrlProposal | None:
    """The board a pasted public board URL would declare for ``company``, or ``None``.

    ``None`` when the URL is no public Greenhouse, Lever or Ashby board URL, or when the
    company or the board is already declared.
    """
    proposal = propose_from_url(url, company, registry)
    if isinstance(proposal, UrlRefused) or not proposal.target.is_board:
        return None
    return proposal


def usable_sitemaps(host: str, urls: Iterable[str]) -> tuple[str, ...]:
    """The ``Sitemap:`` URLs an entry may record: ``https`` on its own ``host``, in order.

    Hosts are compared in IDNA ASCII. A sitemap on another host is left out, so recording one
    never adds a host Bruno did not accept; so is one on a job board, one longer than
    :data:`~propulse.domain.url_targets.MAX_URL_LENGTH`, or one with a fragment. At most
    :data:`MAX_SITEMAPS`, each once.
    """
    wanted = url_host(f"https://{host.strip()}/") or ""
    kept: list[str] = []
    for raw in urls:
        url = raw.strip()
        if not wanted or len(url) > MAX_URL_LENGTH or "#" in url or url in kept:
            continue
        if url_host(url) != wanted or job_board_of(wanted) is not None:
            continue
        kept.append(url)
        if len(kept) == MAX_SITEMAPS:
            break
    return tuple(kept)


def with_recorded_sitemaps(
    declarations: Iterable[Declaration], recorded: Mapping[UUID, tuple[str, ...]]
) -> tuple[Declaration, ...]:
    """``declarations`` with each ``generic`` entry's latest recorded sitemaps, when it has any.

    A sitemap kept is on the entry's own host (:func:`usable_sitemaps`), checked again here.
    """
    out: list[Declaration] = []
    for declaration in declarations:
        entry = declaration.entry
        found = recorded.get(declaration.id, ())
        if entry is None or entry.kind is not AtsKind.GENERIC or not found or not entry.host:
            out.append(declaration)
            continue
        sitemaps = usable_sitemaps(entry.host, found)
        if not sitemaps:
            out.append(declaration)
            continue
        changed = dataclasses.replace(entry, sitemaps=sitemaps)
        out.append(dataclasses.replace(declaration, entry=changed))
    return tuple(out)


def accepted_hosts(
    declarations: Iterable[Declaration], since: str | None = None
) -> tuple[AcceptedHost, ...]:
    """The hosts of the entries accepted in the app at or after ``since``, revoked or not.

    One row per host, in acceptance order, with when the entry was revoked if it was; a
    Greenhouse, Lever or Ashby entry adds no host. An entry accepted and revoked within the
    window is listed too: its host was readable for a while.

    Args:
        declarations: Every declaration, oldest first.
        since: A store timestamp or a ``YYYY-MM-DD`` date; ``None`` lists them all.
    """
    rows = tuple(declarations)
    revoked = {
        d.entry_id: d.decided_at
        for d in rows
        if d.action is DeclarationAction.REVOKED and d.entry_id is not None
    }
    found: list[AcceptedHost] = []
    for declaration in rows:
        entry = declaration.entry
        if declaration.action is not DeclarationAction.ACCEPTED or entry is None:
            continue
        if since is not None and declaration.decided_at < since:
            continue
        found.extend(
            AcceptedHost(
                host,
                entry.name,
                entry.kind,
                declaration.provenance,
                declaration.decided_at,
                revoked.get(declaration.id),
            )
            for host in sorted(employer_hosts(entry))
        )
    return tuple(found)
