"""The registry proposes itself: probed boards, proposals and Bruno's declarations (story 8.6a).

ADR-0010 as amended 2026-10-04: discovery proposes, the user declares. For a digest company the
registry does not declare, :func:`derive_slugs` turns its name, and its name alone, into at most
two board slugs: the normalised name joined and hyphenated, legal suffixes stripped (a name of
one token gives that token alone). Each is tried on the public Greenhouse, Lever and Ashby list
endpoints, and each try is one :class:`NewProbe`: ``proposed`` only when the board lists a
posting matching one of that company's digest offers at the resolution floor
(:class:`MatchedPosting`) and the board is the company's own (:func:`board_is_the_company`: the
board's name matches the company where the API gives it, else two matching postings); otherwise
``board_without_match``, ``not_found`` or ``unreachable``. :func:`probe_due` says when a try may
be repeated: never after a proposal, 30 days after a ``not_found``, ``RETRY_AFTER`` after an
``unreachable``, and after a ``board_without_match`` only once a newer digest offer arrived.

A :class:`Declaration` is one append-only row of Bruno's: ``accepted`` (an entry declared in the
app, with its provenance and evidence), ``rejected`` (a proposed board set aside), ``revoked``
(an accepted entry no longer read) or ``excluded`` (a company never searched again; a revoked
entry's company counts as excluded too, :func:`excluded_companies`). :func:`merge_registry`
merges the active accepted entries over the file's: on a name, alias, board or host collision
the file wins and the accepted entry is ``shadowed``.

A company on the configured denylist (:class:`Denylist`: aggregators, staffing firms and the job
boards themselves) or whose name normalises to fewer than three characters is never probed.
Audit entries name a company by :func:`company_hash`, a keyed hash (HMAC-SHA256 under a secret
created per install and kept in the store), never by name. Nothing here fetches anything or
reads the store.
"""

import hashlib
import hmac
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum, unique
from types import MappingProxyType
from typing import Final
from uuid import UUID

from propulse.domain.careers import PostingRef
from propulse.domain.employers import (
    ASHBY_API_HOST,
    GREENHOUSE_API_HOST,
    LEVER_API_HOST,
    AtsKind,
    Employer,
    EmployerRegistry,
    employer_hosts,
)
from propulse.domain.hashing import SHORT_HASH_LENGTH, short_hash
from propulse.domain.job_boards import job_board_of
from propulse.domain.resolution import RETRY_AFTER, normalise_name
from propulse.domain.run_keys import KEY_SEPARATOR

PROBE_KINDS: Final = (AtsKind.GREENHOUSE, AtsKind.LEVER, AtsKind.ASHBY)
"""The public ATS boards probed, in this order: their API hosts are already declared."""
PROBE_HOSTS: Final[Mapping[AtsKind, str]] = MappingProxyType(
    {
        AtsKind.GREENHOUSE: GREENHOUSE_API_HOST,
        AtsKind.LEVER: LEVER_API_HOST,
        AtsKind.ASHBY: ASHBY_API_HOST,
    }
)
"""The one host each probed kind is asked on: its documented public API."""
PUBLIC_BOARD_HOSTS: Final[Mapping[AtsKind, str]] = MappingProxyType(
    {
        AtsKind.GREENHOUSE: "boards.greenhouse.io",
        AtsKind.LEVER: "jobs.lever.co",
        AtsKind.ASHBY: "jobs.ashbyhq.com",
    }
)
"""Where Bruno would see each kind's board in a browser: linked on a proposal, never fetched."""
MAX_SLUGS: Final = 2
MIN_COMPANY_CHARS: Final = 3
"""A company whose normalised name has fewer letters and digits than this is never probed."""
MIN_UNNAMED_MATCHES: Final = 2
"""A board whose API gives no name must match this many of the company's offers."""
NOT_FOUND_RETRY: Final = timedelta(days=30)
"""How long a ``not_found`` board waits before it is probed again."""
UNREACHABLE_RETRY: Final = RETRY_AFTER
DEFAULT_BACKOFF: Final = RETRY_AFTER
"""How long a host that answered a 429 or a 5xx without ``Retry-After`` is left alone."""
MAX_BACKOFF: Final = timedelta(days=7)
"""The longest ``Retry-After`` honoured."""
PROBE_MARKER: Final = "probe"
SLUG_PATTERN: Final = re.compile(r"[a-z0-9][a-z0-9-]{0,99}")
BOARD_NAME_MISMATCH: Final = "board_name_mismatch"
"""The board answered with a name that is not the company's: a homonym, not proposed."""
UNVERIFIED_SINGLE_MATCH: Final = "unverified_single_match"
"""The board gives no name and matched one offer only: not proposed until it matches two."""

LEGAL_SUFFIXES: Final = frozenset(
    {
        "sas",
        "sasu",
        "sa",
        "sarl",
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "llc",
        "llp",
        "plc",
        "gmbh",
        "ag",
        "bv",
        "nv",
        "se",
        "spa",
        "corp",
        "corporation",
        "co",
        "company",
        "group",
        "groupe",
        "holding",
        "holdings",
        "france",
    }
)
"""Trailing tokens stripped from a company name before its slugs are derived."""

_PARENTHESES: Final = re.compile(r"\([^)]*\)")
_NOT_SLUG: Final = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Denylist:
    """The companies never probed (``careers.toml``).

    Attributes:
        prefixes: Names refused as the whole normalised name or its first words
            (``randstad`` refuses ``Randstad Digital``).
        exact: Names refused only as the whole normalised name (``spring`` refuses ``Spring``
            and not ``Springfield Robotics`` nor ``Spring Health``).
    """

    prefixes: tuple[str, ...] = ()
    exact: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProbeLimits:
    """The probe's caps for one run (``careers.toml``).

    Attributes:
        max_companies: Digest companies one run probes; 0 turns the probe off.
        max_slugs: Slugs tried per company, 1 or 2.
        requests_per_host: Requests one run sends to one API host, ``robots.txt`` included.
        offer_window: Only companies with an offer stored this recently are probed.
        interval: The least time between two probe runs, across restarts.
        max_seconds: A run's wall-clock cap, checked between two tries.
        denylist: The companies never probed.
    """

    max_companies: int
    max_slugs: int
    requests_per_host: int
    offer_window: timedelta = timedelta(days=60)
    interval: timedelta = timedelta(hours=12)
    max_seconds: float = 300.0
    denylist: Denylist = Denylist()


@unique
class ProbeOutcome(StrEnum):
    """What one probed board came to."""

    PROPOSED = "proposed"
    """The company's own board lists a posting matching one of its digest offers."""
    BOARD_WITHOUT_MATCH = "board_without_match"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"


@unique
class BoardStatus(StrEnum):
    """What one board read said, before matching."""

    FOUND = "found"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class BoardRead:
    """One probe of one board slug.

    Attributes:
        status: ``found`` (the board answered with its list, maybe empty), ``not_found`` or
            ``unreachable``.
        postings: The postings listed; empty unless ``found``.
        cause: The named cause of a ``not_found`` or ``unreachable``.
        stop_host: The host is left alone for the rest of the run: a 429, a 5xx, a network
            error or a timeout, its ``robots.txt`` unavailable or disallowing, the cap reached.
        backoff: The host asked to be left alone (a 429 or a 5xx): kept across runs.
        retry_after_s: The seconds its ``Retry-After`` asked for, when it named some.
        http_status: The HTTP status of a back-off answer.
    """

    status: BoardStatus
    postings: tuple[PostingRef, ...] = ()
    cause: str | None = None
    stop_host: bool = False
    backoff: bool = False
    retry_after_s: float | None = None
    http_status: int | None = None


@dataclass(frozen=True)
class MatchedPosting:
    """One digest offer and the board posting it matched.

    Attributes:
        offer_id: The digest offer.
        title: The posting's title.
        location: The posting's location, when the board gives it.
        url: The posting's public URL.
        similarity: Its similarity to the offer, per mille, the location penalty applied.
    """

    offer_id: UUID
    title: str
    location: str | None
    url: str
    similarity: int


@dataclass(frozen=True)
class NewProbe:
    """One probe, before it is stored.

    Attributes:
        company: The company as its digest offers spell it.
        company_key: :func:`company_key` of it.
        kind: ``greenhouse``, ``lever`` or ``ashby``.
        slug: The board slug tried.
        outcome: What it came to.
        cause: The named cause of a ``not_found``, ``unreachable`` or ``board_without_match``.
        matches: The offers it matched, best first; empty unless ``proposed``.
        run_key: The probe run's key.
    """

    company: str
    company_key: str
    kind: AtsKind
    slug: str
    outcome: ProbeOutcome
    cause: str | None
    matches: tuple[MatchedPosting, ...]
    run_key: str


@dataclass(frozen=True)
class StoredProbe(NewProbe):
    """A stored probe: its id (UUIDv7) and when it ran (UTC ISO-8601, trailing ``Z``)."""

    id: UUID
    probed_at: str


@dataclass(frozen=True)
class HostBackoff:
    """A public ATS API host that asked to be left alone, until when (a store timestamp)."""

    host: str
    http_status: int
    until: str


@unique
class DeclarationAction(StrEnum):
    """Bruno's decision one declaration row records."""

    ACCEPTED = "accepted"
    REJECTED = "rejected"
    REVOKED = "revoked"
    EXCLUDED = "excluded"
    """The company is never searched again ("Ne plus chercher cette entreprise")."""


@unique
class Provenance(StrEnum):
    """Where an accepted entry came from."""

    PROBE = "probe"
    URL = "url"


@dataclass(frozen=True, kw_only=True)
class NewDeclaration:
    """One declaration row, before it is stored.

    Attributes:
        action: ``accepted``, ``rejected``, ``revoked`` or ``excluded``.
        provenance: ``probe`` (a probed board) or ``url`` (a pasted URL, story 8.6b).
        company: The company, as its digest offers spell it (the entry's name otherwise).
        entry: The registry entry declared, set aside or revoked; ``None`` for ``excluded``.
        evidence: What Bruno saw: the matched postings.
        probe_id: The proposal decided, when it came from a probe.
        entry_id: The ``accepted`` row a revocation ends; ``None`` otherwise.
    """

    action: DeclarationAction
    provenance: Provenance
    company: str
    entry: Employer | None = None
    evidence: tuple[MatchedPosting, ...] = ()
    probe_id: UUID | None = None
    entry_id: UUID | None = None

    @property
    def company_key(self) -> str:
        """:func:`company_key` of the company."""
        return company_key(self.company)


@dataclass(frozen=True, kw_only=True)
class Declaration(NewDeclaration):
    """A stored declaration: its id (UUIDv7) and when Bruno decided."""

    id: UUID
    decided_at: str


@dataclass(frozen=True)
class MergedRegistry:
    """The registry a run reads: the file's entries, then the active accepted ones.

    Attributes:
        registry: The merged registry.
        app_entries: The active accepted entries in it.
        shadowed: The active accepted entries left out, because a file entry (or an accepted
            entry before them) shares their name, an alias, or their board: the file wins.
    """

    registry: EmployerRegistry
    app_entries: tuple[Declaration, ...] = ()
    shadowed: tuple[Declaration, ...] = ()


def company_key(company: str) -> str:
    """A company as compared: :func:`~propulse.domain.resolution.normalise_name`."""
    return normalise_name(company)


def company_hash(company: str, secret: bytes) -> str:
    """The keyed hash an audit entry names a company by, never its name.

    HMAC-SHA256 of :func:`company_key` under the install's secret, 16 hex characters: the
    audit log, readable from the CLI, cannot be reversed by hashing a list of employer names.
    """
    digest = hmac.new(secret, company_key(company).encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()[:SHORT_HASH_LENGTH]


def _letters(key: str) -> int:
    return sum(1 for char in key if char.isalnum())


def is_denylisted(company: str, denylist: Denylist) -> bool:
    """Whether ``company`` is on the denylist: an aggregator, a staffing firm or a job board."""
    key = company_key(company)
    joined = key.replace(" ", "")
    for name in denylist.prefixes:
        wanted = company_key(name)
        if wanted and (
            key == wanted or key.startswith(wanted + " ") or joined == wanted.replace(" ", "")
        ):
            return True
    return any(key == company_key(name) for name in denylist.exact if company_key(name))


def is_probeable(company: str, denylist: Denylist) -> bool:
    """Whether ``company`` may be probed: not denylisted, three letters or digits at least."""
    return _letters(company_key(company)) >= MIN_COMPANY_CHARS and not is_denylisted(
        company, denylist
    )


def _folded(text: str) -> str:
    """NFKC, casefold, accents dropped."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", folded)
        if not unicodedata.category(char).startswith("M")
    )


def name_tokens(name: str) -> tuple[str, ...]:
    """A name's slug tokens: parentheses dropped, apostrophes joined, legal suffixes stripped."""
    text = _PARENTHESES.sub(" ", _folded(name))
    text = re.sub(r"['’]", "", text)
    tokens = [token for token in _NOT_SLUG.split(text) if token]
    while len(tokens) > 1 and tokens[-1] in LEGAL_SUFFIXES:
        tokens.pop()
    return tuple(tokens)


def derive_slugs(company: str, limit: int = MAX_SLUGS) -> tuple[str, ...]:
    """The board slugs a company name yields, best first, at most ``limit`` (and two).

    Derived from the name alone: the tokens joined (``mistralai``) and hyphenated
    (``mistral-ai``); a name of one token gives that token alone (``datadog``). Accents are
    folded, ``&`` and other punctuation separate tokens, an apostrophe joins them (``L'Oréal``
    gives ``loreal``), anything in parentheses is dropped (``(BCG)``), and trailing legal
    suffixes (``SAS``, ``Inc.``, ``Group``, ``France``) are stripped. A name with fewer than
    three letters or digits yields none; the denylist is the caller's (:func:`is_probeable`).
    """
    if _letters(company_key(company)) < MIN_COMPANY_CHARS:
        return ()
    tokens = name_tokens(company)
    if not tokens:
        return ()
    candidates = (tokens[0],) if len(tokens) == 1 else ("".join(tokens), "-".join(tokens))
    kept = [slug for slug in candidates if SLUG_PATTERN.fullmatch(slug)]
    return tuple(kept[: max(0, min(limit, MAX_SLUGS))])


def board_is_the_company(
    company: str, board_name: str | None, matches: tuple[MatchedPosting, ...]
) -> tuple[bool, str | None]:
    """Whether a board that matched ``matches`` may be proposed as ``company``'s own.

    With the board's name (Greenhouse gives it), the two names must have the same slug tokens.
    Without it (Lever and Ashby give none), at least :data:`MIN_UNNAMED_MATCHES` of the
    company's offers must match.

    Returns:
        Whether it may, and the cause it may not (``board_name_mismatch`` or
        ``unverified_single_match``).
    """
    if board_name is not None:
        same = name_tokens(board_name) == name_tokens(company)
        return (True, None) if same else (False, BOARD_NAME_MISMATCH)
    if len({match.offer_id for match in matches}) >= MIN_UNNAMED_MATCHES:
        return True, None
    return False, UNVERIFIED_SINGLE_MATCH


def probe_run_key(started_at: str) -> str:
    """The careers run key of one probe run: ``short_hash(probe | started_at)``."""
    return short_hash(KEY_SEPARATOR.join((PROBE_MARKER, started_at)))


@dataclass(frozen=True)
class RetryCutoffs:
    """The store timestamps before which a negative probe may be repeated.

    Attributes:
        not_found_before: Now minus :data:`NOT_FOUND_RETRY`.
        unreachable_before: Now minus :data:`UNREACHABLE_RETRY`.
    """

    not_found_before: str
    unreachable_before: str


def probe_due(latest: StoredProbe | None, cutoffs: RetryCutoffs, newest_offer_at: str) -> bool:
    """Whether a board may be probed again, given its latest probe.

    Never after a proposal (pending, accepted or rejected); after a ``not_found``, once
    :data:`NOT_FOUND_RETRY` passed; after an ``unreachable``, once :data:`UNREACHABLE_RETRY`
    passed; after a ``board_without_match``, once the company has a digest offer stored after
    that probe (``newest_offer_at``, the store's timestamp).
    """
    if latest is None:
        return True
    if latest.outcome is ProbeOutcome.PROPOSED:
        return False
    if latest.outcome is ProbeOutcome.NOT_FOUND:
        return latest.probed_at < cutoffs.not_found_before
    if latest.outcome is ProbeOutcome.UNREACHABLE:
        return latest.probed_at < cutoffs.unreachable_before
    return newest_offer_at > latest.probed_at


def board_key(probe: NewProbe) -> tuple[str, AtsKind, str]:
    """``(company_key, kind, slug)``: one company's one board."""
    return probe.company_key, probe.kind, probe.slug


def latest_probes(
    probes: Iterable[StoredProbe],
) -> Mapping[tuple[str, AtsKind, str], StoredProbe]:
    """The latest probe of each board, ``probes`` oldest first."""
    return MappingProxyType({board_key(probe): probe for probe in probes})


def decided_probe_ids(declarations: Iterable[Declaration]) -> frozenset[UUID]:
    """The proposals Bruno decided, accepted or rejected."""
    return frozenset(
        d.probe_id
        for d in declarations
        if d.probe_id is not None
        and d.action in {DeclarationAction.ACCEPTED, DeclarationAction.REJECTED}
    )


def excluded_companies(declarations: Iterable[Declaration]) -> frozenset[str]:
    """The companies never probed again: those excluded, and those whose entry was revoked."""
    return frozenset(
        d.company_key
        for d in declarations
        if d.action in {DeclarationAction.EXCLUDED, DeclarationAction.REVOKED}
    )


def latest_rejections(declarations: Iterable[Declaration]) -> Mapping[str, str]:
    """When each company's latest board was set aside, by company key."""
    return MappingProxyType(
        {
            d.company_key: d.decided_at
            for d in declarations
            if d.action is DeclarationAction.REJECTED
        }
    )


def pending_probes(
    probes: Iterable[StoredProbe], declarations: Iterable[Declaration]
) -> tuple[StoredProbe, ...]:
    """The proposals Bruno has not decided yet, of companies not excluded, oldest first."""
    rows = tuple(declarations)
    decided = decided_probe_ids(rows)
    excluded = excluded_companies(rows)
    return tuple(
        probe
        for probe in probes
        if probe.outcome is ProbeOutcome.PROPOSED
        and probe.id not in decided
        and probe.company_key not in excluded
    )


def active_entries(declarations: Iterable[Declaration]) -> tuple[Declaration, ...]:
    """The ``accepted`` rows no ``revoked`` row ended, oldest first."""
    rows = tuple(declarations)
    revoked = frozenset(
        d.entry_id for d in rows if d.action is DeclarationAction.REVOKED and d.entry_id
    )
    return tuple(
        d
        for d in rows
        if d.action is DeclarationAction.ACCEPTED and d.entry is not None and d.id not in revoked
    )


def entry_keys(entry: Employer) -> frozenset[str]:
    """An entry's name and aliases, normalised: what a collision compares."""
    return frozenset(k for k in (company_key(n) for n in (entry.name, *entry.aliases)) if k)


def registry_keys(registry: EmployerRegistry) -> frozenset[str]:
    """Every name and alias the registry declares, normalised."""
    return frozenset(key for entry in registry.employers for key in entry_keys(entry))


def entry_board(entry: Employer) -> tuple[AtsKind, str] | None:
    """``(kind, board)`` of a Greenhouse, Lever or Ashby entry; ``None`` for another kind."""
    return None if entry.board is None else (entry.kind, entry.board.casefold())


def registry_boards(registry: EmployerRegistry) -> frozenset[tuple[AtsKind, str]]:
    """Every public board the registry declares."""
    return frozenset(b for entry in registry.employers if (b := entry_board(entry)) is not None)


def on_a_job_board(entry: Employer) -> str | None:
    """The job board one of ``entry``'s hosts is on, or ``None``."""
    return next(
        (board for host in sorted(employer_hosts(entry)) if (board := job_board_of(host))),
        None,
    )


def merge_registry(file: EmployerRegistry, accepted: Iterable[Declaration]) -> MergedRegistry:
    """The file's entries, then each active accepted one that collides with nothing before it.

    An accepted entry sharing a name, an alias, its board or one of its hosts with a file
    entry, or with an accepted entry merged before it, is ``shadowed``: the file wins, and boot
    never fails on a click. An accepted entry on a job board is left out.
    """
    taken = registry_keys(file)
    boards = registry_boards(file)
    hosts = frozenset(host for entry in file.employers for host in employer_hosts(entry))
    kept: list[Declaration] = []
    shadowed: list[Declaration] = []
    for declaration in accepted:
        entry = declaration.entry
        if entry is None or on_a_job_board(entry) is not None:
            continue
        keys = entry_keys(entry)
        board = entry_board(entry)
        own = employer_hosts(entry)
        if keys & taken or (board is not None and board in boards) or own & hosts:
            shadowed.append(declaration)
            continue
        taken = taken | keys
        boards = boards if board is None else boards | {board}
        hosts = hosts | own
        kept.append(declaration)
    merged = EmployerRegistry((*file.employers, *(d.entry for d in kept if d.entry is not None)))
    return MergedRegistry(merged, tuple(kept), tuple(shadowed))


def board_label(kind: AtsKind, slug: str) -> str:
    """The board as Bruno would find it, ``jobs.lever.co/mistral``."""
    host = PUBLIC_BOARD_HOSTS.get(kind)
    return slug if host is None else f"{host}/{slug}"


def board_url(kind: AtsKind, slug: str) -> str | None:
    """The board's public page, ``https://jobs.lever.co/mistral``: a link for Bruno's browser."""
    host = PUBLIC_BOARD_HOSTS.get(kind)
    return None if host is None else f"https://{host}/{slug}"


def offers_of(entry: Employer, companies: Iterable[tuple[UUID, str]]) -> tuple[UUID, ...]:
    """The offer ids among ``companies`` (id, company) whose company is one of ``entry``'s."""
    keys = entry_keys(entry)
    return tuple(offer_id for offer_id, company in companies if company_key(company) in keys)


def proposed_entry(probe: StoredProbe) -> Employer:
    """The registry entry a proposal declares: the company, its board kind and slug."""
    name = " ".join(probe.company.split())
    return Employer(name=name, aliases=(name,), kind=probe.kind, board=probe.slug)


def backoff_delay(retry_after_s: float | None) -> timedelta:
    """How long a host that answered a 429 or a 5xx is left alone, across runs.

    Its ``Retry-After`` is honoured up to :data:`MAX_BACKOFF`; without one,
    :data:`DEFAULT_BACKOFF`.
    """
    if retry_after_s is None:
        return DEFAULT_BACKOFF
    return min(timedelta(seconds=max(0.0, retry_after_s)), MAX_BACKOFF)
