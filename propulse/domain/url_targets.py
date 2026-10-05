"""What a pasted apply URL would declare, read from the URL alone (story 8.6b, ADR-0010).

:func:`classify_url` reads a URL without the registry and answers a :class:`UrlTarget` or a
:class:`UrlRefused` with its own reason. Nothing here fetches anything.

- **The floor.** ``https`` on port 443 only (:func:`~propulse.domain.careers_urls.url_host`),
  at most :data:`MAX_URL_LENGTH` characters, the host IDNA 2008-normalised as httpx sends it,
  and a public DNS name (:func:`public_host`): no IP literal, no label starting or ending with a
  hyphen, no ``localhost``, Docker, ``.internal``, ``.local``, ``.lan``, ``.home``, ``.corp``,
  ``.intranet``, ``.box``, ``.test``, ``.example``, ``.invalid``, ``.onion`` or single-label
  name. The target carries the URL rebuilt with the ASCII host, which is what is stored, read
  and compared.
- **Job boards** (LinkedIn first) are refused by name, before anything else.
- **The public ATS APIs** (``ATS_API_HOSTS``) are never a company's site: a URL on one gives the
  board its path names (``/v1/boards/<slug>``, ``/v0/postings/<slug>``,
  ``/posting-api/job-board/<slug>``), or is refused.
- **Public boards** (Greenhouse, Lever, Ashby, their EU hosts included) give a board target,
  the slug from the path's first segment followed by a job, or from Greenhouse's embed
  ``?for=<slug>``.
- **Workday**: ``<tenant>.wd<N>.myworkdayjobs.com/[<locale>/]<site>/job/...`` and
  ``wd<N>.myworkdaysite.com/[<locale>/]recruiting/<tenant>/<site>/...``; a Workday
  implementation host (``myworkdayjobs-impl.com``) is refused.
- **Any other multi-tenant ATS host** (SmartRecruiters, Workable, JOIN, Personio, or a
  Greenhouse, Lever or Ashby host that is neither a board nor its API) is refused by name: it is
  never one company's site, and ProPulse has no reader for it.
- **Any other public host** gives a ``generic`` target.

A refusal never names an arbitrary pasted token: only a host that passed the floor, or a job
board or an ATS by its own name.
"""

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum, unique
from types import MappingProxyType
from typing import Final

from propulse.domain.ats import AtsType, ats_of
from propulse.domain.careers_urls import BOARD_HOSTS, RESERVED_SLUGS, ascii_url, url_host
from propulse.domain.employers import (
    ASHBY_API_HOST,
    GREENHOUSE_API_HOST,
    LEVER_API_HOST,
    AtsKind,
)
from propulse.domain.hosts import is_on
from propulse.domain.job_boards import job_board_of

MAX_URL_LENGTH: Final = 2048
WORKDAY_JOB_SEGMENT: Final = "job"
WORKDAY_RECRUITING_SEGMENT: Final = "recruiting"
WORKDAY_IMPL_DOMAIN: Final = "myworkdayjobs-impl.com"
GREENHOUSE_EMBED: Final = "embed"
GREENHOUSE_EMBED_SLUG: Final = "for"
EU_BOARD_HOSTS: Final[Mapping[str, AtsKind]] = MappingProxyType(
    {"jobs.eu.lever.co": AtsKind.LEVER, "job-boards.eu.greenhouse.io": AtsKind.GREENHOUSE}
)
"""The EU public boards: proposed as boards, like the others."""
API_BOARD_PATHS: Final[Mapping[str, tuple[AtsKind, tuple[str, ...]]]] = MappingProxyType(
    {
        GREENHOUSE_API_HOST: (AtsKind.GREENHOUSE, ("v1", "boards")),
        LEVER_API_HOST: (AtsKind.LEVER, ("v0", "postings")),
        ASHBY_API_HOST: (AtsKind.ASHBY, ("posting-api", "job-board")),
    }
)
"""Each public ATS API host, its kind and the path segments before the board slug."""
ATS_NAMES: Final[Mapping[AtsType, str]] = MappingProxyType(
    {
        AtsType.GREENHOUSE: "Greenhouse",
        AtsType.LEVER: "Lever",
        AtsType.ASHBY: "Ashby",
        AtsType.SMARTRECRUITERS: "SmartRecruiters",
        AtsType.JOIN: "JOIN",
        AtsType.PERSONIO: "Personio",
    }
)
"""The multi-tenant ATSs refused by name when a host of theirs has no reader."""
WORKABLE_DOMAIN: Final = "workable.com"
WORKABLE_NAME: Final = "Workable"

_HOST_CHARACTERS: Final = re.compile(r"[a-z0-9.-]+")
_TOP_LABEL: Final = re.compile(r"[a-z][a-z0-9-]*")
_WORKDAY_JOBS_HOST: Final = re.compile(
    r"(?P<tenant>[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.wd\d+\.myworkdayjobs\.com"
)
_WORKDAY_SITE_HOST: Final = re.compile(r"wd\d+\.myworkdaysite\.com")
_LOCALE: Final = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,4})?")
"""``en``, ``en-US``, ``es-419``, ``fil-PH``."""
_REGION_LOCALE: Final = re.compile(r"[a-z]{2,3}-[A-Za-z0-9]{2,4}")
"""A locale with its region: never a career site, even before ``job``."""
_SITE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_TENANT: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
_SLUG: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_REFUSED_NAMES: Final = frozenset(
    {"localhost", "host.docker.internal", "gateway.docker.internal", "kubernetes.docker.internal"}
)
REFUSED_SUFFIXES: Final = (
    ".localhost",
    ".internal",
    ".local",
    ".localdomain",
    ".home.arpa",
    ".lan",
    ".home",
    ".corp",
    ".intranet",
    ".box",
    ".test",
    ".example",
    ".invalid",
    ".onion",
)
"""Names that are never public: special-use, private-use and reserved suffixes."""


@unique
class UrlRefusal(StrEnum):
    """Why a pasted URL proposes no entry."""

    TOO_LONG = "too_long"
    NOT_HTTPS = "not_https"
    """Not ``https`` on port 443, or not a usable URL."""
    JOB_BOARD = "job_board"
    """LinkedIn or another job board: refused by name, as always."""
    HOST_NOT_PUBLIC = "host_not_public"
    """An IP literal, a local, private or reserved name, or not a valid DNS name."""
    ATS_API_NO_BOARD = "ats_api_no_board"
    """A public ATS API URL whose path names no board."""
    BOARD_NO_JOB = "board_no_job"
    """A public board URL that names a board but no job."""
    NO_READER = "no_reader"
    """A multi-tenant ATS host ProPulse has no reader for (SmartRecruiters, Workable...)."""
    WORKDAY_IMPL = "workday_impl"
    """A Workday implementation (test) tenant."""
    WORKDAY_UNPARSED = "workday_unparsed"
    """A Workday host whose tenant cannot be read from it."""
    WORKDAY_NO_SITE = "workday_no_site"
    """A Workday URL whose career site cannot be read from its path."""
    NO_COMPANY = "no_company"
    """The Offer's company normalises to nothing: an entry needs a name."""
    DECLARED = "declared"
    """The company, the host or the board is already declared."""


@dataclass(frozen=True)
class UrlRefused:
    """A pasted URL that proposes nothing.

    Attributes:
        reason: Why.
        host: The host as named to Bruno, only once it passed the floor; ``None`` otherwise.
        named: The job board or the ATS it is refused as, by its own name.
    """

    reason: UrlRefusal
    host: str | None = None
    named: str | None = None


@dataclass(frozen=True)
class UrlTarget:
    """What a pasted URL would declare, before a company names it.

    Attributes:
        kind: ``workday``, ``generic``, or ``greenhouse``, ``lever`` or ``ashby`` for a board.
        host: The host to declare (IDNA ASCII, lower case); the board's own host for a board.
        url: The URL rebuilt with that ASCII host: what is stored, read and compared.
        tenant: The Workday tenant.
        site: The Workday career site.
        board: The board slug.
    """

    kind: AtsKind
    host: str
    url: str
    tenant: str | None = None
    site: str | None = None
    board: str | None = None

    @property
    def is_board(self) -> bool:
        """Whether it is a public ATS board, read through its API and never fetched itself."""
        return self.board is not None


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host.replace(".", "").isdigit()  # a decimal or dotted numeric spelling
    return True


def public_host(host: str) -> str | None:
    """``host`` when it is a public DNS name in IDNA ASCII, else ``None``.

    Letters, digits, ``-`` and ``.`` only, at least two labels, none empty and none starting or
    ending with a hyphen, the last one alphabetic; no IP literal and no special-use, private-use
    or reserved name (:data:`REFUSED_SUFFIXES`).
    """
    ascii_host = host.rstrip(".").lower()
    if not ascii_host.isascii() or not _HOST_CHARACTERS.fullmatch(ascii_host):
        return None
    labels = ascii_host.split(".")
    if len(labels) < 2 or not all(labels) or not _TOP_LABEL.fullmatch(labels[-1]):  # noqa: PLR2004
        return None
    if any(label.startswith("-") or label.endswith("-") for label in labels):
        return None
    if _is_ip_literal(ascii_host) or ascii_host in _REFUSED_NAMES:
        return None
    if ascii_host.endswith(REFUSED_SUFFIXES):
        return None
    return ascii_host


def path_segments(url: str) -> tuple[str, ...]:
    """The non-empty segments of an ``https`` URL's path, query and fragment left out."""
    rest = url.strip()[len("https://") :]
    rest = re.split(r"[?#]", rest, maxsplit=1)[0]
    _, _, path = rest.partition("/")
    return tuple(segment for segment in path.split("/") if segment)


def query_value(url: str, name: str) -> str | None:
    """The first value of the query parameter ``name``, as written (no decoding), or ``None``."""
    query = url.strip().split("#", 1)[0].partition("?")[2]
    for pair in query.split("&"):
        key, equals, value = pair.partition("=")
        if equals and key == name:
            return value
    return None


def _without_locale(segments: tuple[str, ...]) -> tuple[str, ...]:
    return segments[1:] if segments and _LOCALE.fullmatch(segments[0]) else segments


def workday_site(segments: tuple[str, ...]) -> str | None:
    """The career site a ``myworkdayjobs.com`` path names, or ``None``.

    ``/<site>/job/...`` and ``/<locale>/<site>/job/...`` give ``<site>``: the segment before
    ``job``, even of two lowercase letters, unless it is a locale with its region (``en-US``,
    ``es-419``). Without ``job``, the first segment that is no locale
    (``/fr-FR/<site>/details/...``).
    """
    if WORKDAY_JOB_SEGMENT in segments:
        at = segments.index(WORKDAY_JOB_SEGMENT)
        site = segments[at - 1] if at > 0 else None
        if site is None or _REGION_LOCALE.fullmatch(site):
            return None
    else:
        site = next((s for s in segments if not _LOCALE.fullmatch(s)), None)
    return site if site is not None and _SITE.fullmatch(site) else None


def workday_site_path(segments: tuple[str, ...]) -> tuple[str, str] | None:
    """The tenant and site a ``myworkdaysite.com`` path names: ``/recruiting/<tenant>/<site>``."""
    rest = _without_locale(segments)
    if len(rest) < 3 or rest[0] != WORKDAY_RECRUITING_SEGMENT:  # noqa: PLR2004
        return None
    tenant, site = rest[1], rest[2]
    if not _TENANT.fullmatch(tenant) or not _SITE.fullmatch(site) or site == WORKDAY_JOB_SEGMENT:
        return None
    return tenant, site


def _slug(value: str) -> str | None:
    return value if _SLUG.fullmatch(value) and value.casefold() not in RESERVED_SLUGS else None


def _board_target(host: str, url: str, kind: AtsKind) -> UrlTarget | UrlRefused:
    segments = path_segments(url)
    if segments and segments[0] == GREENHOUSE_EMBED and kind is AtsKind.GREENHOUSE:
        wanted = query_value(url, GREENHOUSE_EMBED_SLUG)
        slug = None if wanted is None else _slug(wanted)
        if slug is None:
            return UrlRefused(UrlRefusal.BOARD_NO_JOB, host)
        return UrlTarget(kind=kind, host=host, url=url, board=slug)
    slug = _slug(segments[0]) if segments else None
    if slug is None or len(segments) < 2:  # noqa: PLR2004 - a board slug, then the job
        return UrlRefused(UrlRefusal.BOARD_NO_JOB, host)
    return UrlTarget(kind=kind, host=host, url=url, board=slug)


def _api_target(host: str, url: str) -> UrlTarget | UrlRefused:
    kind, before = API_BOARD_PATHS[host]
    segments = path_segments(url)
    if segments[: len(before)] != before or len(segments) <= len(before):
        return UrlRefused(UrlRefusal.ATS_API_NO_BOARD, host)
    slug = _slug(segments[len(before)])
    if slug is None:
        return UrlRefused(UrlRefusal.ATS_API_NO_BOARD, host)
    return UrlTarget(kind=kind, host=host, url=url, board=slug)


def _workday_target(host: str, url: str) -> UrlTarget | UrlRefused:
    segments = path_segments(url)
    named = _WORKDAY_JOBS_HOST.fullmatch(host)
    if named is not None:
        site = workday_site(segments)
        if site is None:
            return UrlRefused(UrlRefusal.WORKDAY_NO_SITE, host)
        tenant = named["tenant"]
        return UrlTarget(kind=AtsKind.WORKDAY, host=host, url=url, tenant=tenant, site=site)
    if _WORKDAY_SITE_HOST.fullmatch(host):
        parsed = workday_site_path(segments)
        if parsed is None:
            return UrlRefused(UrlRefusal.WORKDAY_NO_SITE, host)
        tenant, site = parsed
        return UrlTarget(kind=AtsKind.WORKDAY, host=host, url=url, tenant=tenant, site=site)
    return UrlRefused(UrlRefusal.WORKDAY_UNPARSED, host)


def _shared_target(host: str, url: str) -> UrlTarget | UrlRefused | None:
    """A target or refusal for a multi-tenant ATS host; ``None`` for any other host."""
    if host in API_BOARD_PATHS:
        return _api_target(host, url)
    board_kind = BOARD_HOSTS.get(host) or EU_BOARD_HOSTS.get(host)
    if board_kind is not None:
        return _board_target(host, url, board_kind)
    if is_on(host, WORKDAY_IMPL_DOMAIN):
        return UrlRefused(UrlRefusal.WORKDAY_IMPL, host, "Workday")
    if is_on(host, WORKABLE_DOMAIN):
        return UrlRefused(UrlRefusal.NO_READER, host, WORKABLE_NAME)
    ats = ats_of(host)
    if ats is AtsType.WORKDAY:
        return _workday_target(host, url)
    if ats in ATS_NAMES:
        return UrlRefused(UrlRefusal.NO_READER, host, ATS_NAMES[ats])
    return None


def classify_url(url: str) -> UrlTarget | UrlRefused:
    """What a pasted URL would declare, or why it declares nothing; the registry is not read."""
    if len(url.strip()) > MAX_URL_LENGTH:
        return UrlRefused(UrlRefusal.TOO_LONG)
    raw = url_host(url)
    rebuilt = ascii_url(url)
    if raw is None or rebuilt is None:
        return UrlRefused(UrlRefusal.NOT_HTTPS)
    board = job_board_of(raw)
    if board is not None:
        return UrlRefused(UrlRefusal.JOB_BOARD, named=board)
    host = public_host(raw)
    if host is None:
        return UrlRefused(UrlRefusal.HOST_NOT_PUBLIC)
    shared = _shared_target(host, rebuilt)
    if shared is not None:
        return shared
    return UrlTarget(kind=AtsKind.GENERIC, host=host, url=rebuilt)
