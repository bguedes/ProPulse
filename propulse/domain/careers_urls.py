"""Which pasted apply URL ProPulse can read for Bruno, and with which reader (story 8.4c).

:func:`readable_target` turns an apply URL Bruno pasted into the registry entry and the
candidate the 8.4a readers take, or ``None`` when ProPulse may not read it. A URL is readable
when it is ``https`` on port 443, names no job board (LinkedIn and every board are refused by
name, first), and either its host is one a registry entry declares (a Workday tenant host, a
sitemap host: read with that entry's reader), or it is a public board URL of Greenhouse
(``boards.greenhouse.io``, ``job-boards.greenhouse.io``), Lever (``jobs.lever.co``) or Ashby
(``jobs.ashbyhq.com``), read through the documented API with the board slug its path gives.
The board hosts themselves are never fetched: the readers only reach the API hosts.

The URL is parsed here by hand, since the domain may not import ``urllib``. Nothing here
fetches anything.
"""

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final
from uuid import UUID

import idna

from propulse.domain.employers import AtsKind, Employer, EmployerRegistry, employer_hosts
from propulse.domain.hashing import short_hash
from propulse.domain.job_boards import job_board_of
from propulse.domain.resolution import Candidate
from propulse.domain.run_keys import KEY_SEPARATOR

HTTPS_SCHEME: Final = "https://"
HTTPS_PORT: Final = "443"
URL_RANK: Final = 1
"""A pasted URL is read as a lone candidate, ranked first."""
URL_SIMILARITY: Final = 1000
"""Bruno chose the URL: it is the posting, at full similarity."""
URL_READ_MARKER: Final = "url_read"
BOARD_HOSTS: Final[Mapping[str, AtsKind]] = MappingProxyType(
    {
        "boards.greenhouse.io": AtsKind.GREENHOUSE,
        "job-boards.greenhouse.io": AtsKind.GREENHOUSE,
        "jobs.lever.co": AtsKind.LEVER,
        "jobs.ashbyhq.com": AtsKind.ASHBY,
    }
)
"""The public board hosts whose postings are read through their ATS's documented API."""
RESERVED_SLUGS: Final = frozenset({"embed"})
"""Greenhouse's embed path is no board."""
_SLUG: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_AUTHORITY_END: Final = re.compile(r"[/?#\\]")


def url_read_run_key(offer_id: UUID, url: str, nonce: UUID) -> str:
    """The careers run key of one pasted URL's read: ``short_hash(url_read | offer | url | nonce)``.

    ``nonce`` is a fresh UUIDv7, so each request opens a run of its own; 16 hex characters, as
    the fetcher requires.
    """
    return short_hash(KEY_SEPARATOR.join((URL_READ_MARKER, str(offer_id), url, str(nonce))))


def url_host(url: str) -> str | None:
    """The host of an ``https`` URL on port 443, lower-cased, a trailing dot dropped.

    A non-ASCII host is encoded with IDNA 2008 (UTS 46), as httpx sends it, so every
    comparison is between ASCII forms.

    Returns:
        The host, or ``None`` when ``url`` is not ``https``, names another port, carries
        credentials, whitespace or a backslash, percent-encodes its authority, has no host, or
        a host IDNA refuses.
    """
    text = url.strip()
    if "\\" in text or any(char.isspace() or not char.isprintable() for char in text):
        return None  # a backslash ends the authority here but not in httpx: refused
    if text[: len(HTTPS_SCHEME)].lower() != HTTPS_SCHEME:
        return None
    authority = _AUTHORITY_END.split(text[len(HTTPS_SCHEME) :], maxsplit=1)[0]
    if "@" in authority or "%" in authority or authority.startswith("["):
        return None
    host, _, port = authority.partition(":")
    if port and port != HTTPS_PORT:
        return None
    host = host.rstrip(".")
    if host.isascii():
        return host.casefold() or None
    try:  # IDNA 2008 with the UTS 46 mapping (``ß`` kept), as httpx sends it
        return idna.encode(host, uts46=True).decode("ascii") or None
    except (idna.IDNAError, UnicodeError):
        return None


def ascii_url(url: str) -> str | None:
    """``url`` with its host in IDNA ASCII and no ``:443``: what is stored, read and compared.

    Returns:
        The URL, or ``None`` when :func:`url_host` refuses it.
    """
    host = url_host(url)
    if host is None:
        return None
    rest = url.strip()[len(HTTPS_SCHEME) :]
    tail = _AUTHORITY_END.split(rest, maxsplit=1)
    return f"{HTTPS_SCHEME}{host}{rest[len(tail[0]) :]}"


def _path_segments(url: str) -> tuple[str, ...]:
    """The non-empty segments of ``url``'s path, query and fragment left out."""
    rest = url.strip()[len(HTTPS_SCHEME) :]
    rest = re.split(r"[?#]", rest, maxsplit=1)[0]
    _, _, path = rest.partition("/")
    return tuple(segment for segment in path.split("/") if segment)


def employer_for_host(registry: EmployerRegistry, host: str) -> Employer | None:
    """The first registry entry that declares ``host`` (its sitemaps' or its Workday tenant's)."""
    wanted = host.rstrip(".").casefold()
    return next((entry for entry in registry.employers if wanted in employer_hosts(entry)), None)


def board_employer(url: str, registry: EmployerRegistry) -> Employer | None:
    """The board entry a public Greenhouse, Lever or Ashby board URL names.

    The registry's own entry of that kind and board when it declares one, else a transient
    entry built from the URL: its kind, and the board slug, the path's first segment.

    Returns:
        The entry, or ``None`` when ``url`` is not on a public board host or has no slug.
    """
    host = url_host(url)
    kind = None if host is None else BOARD_HOSTS.get(host)
    segments = _path_segments(url)
    if kind is None or len(segments) < 2:  # noqa: PLR2004 - a board slug, then the job
        return None
    slug = segments[0]
    if slug.casefold() in RESERVED_SLUGS or not _SLUG.fullmatch(slug):
        return None
    declared = next(
        (e for e in registry.employers if e.kind is kind and e.board == slug),
        None,
    )
    return declared or Employer(name=f"{kind.value}:{slug}", aliases=(slug,), kind=kind, board=slug)


def readable_target(url: str, registry: EmployerRegistry) -> tuple[Employer, Candidate] | None:
    """The entry and the candidate a pasted apply URL is read with, or ``None``.

    Args:
        url: The apply URL as Bruno pasted it.
        registry: The employer registry.

    Returns:
        The registry entry whose host it is, or the board entry its public board URL names,
        with the URL as a lone candidate; ``None`` when it is not ``https`` on port 443, is on
        a job board, or neither a declared host nor a public board URL.
    """
    host = url_host(url)
    if host is None or job_board_of(host) is not None:
        return None
    employer = employer_for_host(registry, host) or board_employer(url, registry)
    if employer is None:
        return None
    candidate = Candidate(
        rank=URL_RANK,
        title="",
        location=None,
        url=ascii_url(url) or url.strip(),
        similarity=URL_SIMILARITY,
    )
    return employer, candidate
