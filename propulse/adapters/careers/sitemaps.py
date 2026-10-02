"""Sitemap indexes: from an employer's sitemap to the postings it lists (ADR-0010, story 8.3a).

:func:`read_sitemap` reads one sitemap through the run (so every URL, a child sitemap's
included, is checked by the fetcher), parses it with ``defusedxml`` (never ``xml.etree``
directly: any DTD, so any entity, is refused, and the sitemap is ``unparseable``), follows
a sitemap index one level down to its ``urlset`` children, and turns each posting URL into a
:class:`PostingRef` by the employer's ATS kind:

- ``phenom``: ``…/job/<id>/<Title-Slug>``, title from the slug, no location;
- ``workday``: ``…/job/<Location>/<Title-Slug>_<Requisition>``, title and location from the
  path, the requisition dropped;
- ``successfactors``: ``…/job/<Title-Slug>/<id>/``, title from the slug, no location;
- ``generic``: any URL with a ``job`` or ``jobs`` path segment, title from the last segment.

Only ``https://`` URLs are postings. A URL no rule recognises is ignored; a sitemap that lists
URLs and no posting is ``empty`` with cause ``no_posting_urls``, a reader that may have broken.
Nothing here sends a request itself, matches an offer or stores anything.
"""

from collections.abc import Callable, Iterable
from types import MappingProxyType
from typing import Final
from urllib.parse import unquote, urlsplit

import defusedxml
import defusedxml.ElementTree as SafeXml

from propulse.domain.careers import (
    INVALID_XML,
    NESTED_INDEX_SKIPPED,
    NO_POSTING_URLS,
    NOT_A_SITEMAP,
    SOURCE_EMPTY,
    IndexResult,
    IndexStatus,
    PostingRef,
    unique_postings,
)
from propulse.domain.employers import AtsKind
from propulse.ports.careers import CareersRun

type PostingRule = Callable[[str], PostingRef | None]
"""Turns a sitemap URL into a posting, or ``None`` when it is not one."""

URLSET: Final = "urlset"
SITEMAP_INDEX: Final = "sitemapindex"
_ENTRY_OF: Final = {URLSET: "url", SITEMAP_INDEX: "sitemap"}
LOC: Final = "loc"
JOB_SEGMENT: Final = "job"
GENERIC_SEGMENTS: Final = frozenset({"job", "jobs"})
HTTPS_PREFIX: Final = "https://"
WORKDAY_SITEMAP: Final = "https://{host}/{site}/siteMap.xml"
PARSE_ERRORS: Final = (SafeXml.ParseError, defusedxml.DefusedXmlException, ValueError)
"""Not XML, an entity or a DTD defusedxml refuses, or bytes it cannot decode."""

type Parsed = tuple[str, tuple[str, ...]]
"""A sitemap's root kind (``urlset`` or ``sitemapindex``) and the URLs it lists."""


def workday_sitemap_url(host: str, site: str) -> str:
    """The sitemap of one Workday career site."""
    return WORKDAY_SITEMAP.format(host=host, site=site)


def deslug(segment: str) -> str:
    """A URL path segment as words: percent-decoded, ``-`` and ``_`` read as spaces."""
    words = unquote(segment).replace("-", " ").replace("_", " ")
    return " ".join(words.split())


def parse_sitemap(body: bytes) -> Parsed | str:
    """The kind of sitemap ``body`` is and the URLs it lists, or the cause it is unparseable.

    Elements are matched by local name, so the sitemaps.org namespace, another or none all read
    alike.
    """
    try:
        root = SafeXml.fromstring(body, forbid_dtd=True)
    except PARSE_ERRORS:
        return INVALID_XML
    kind = _local(root.tag)
    entry = _ENTRY_OF.get(kind)
    if entry is None:
        return NOT_A_SITEMAP
    urls = tuple(
        loc.text.strip()
        for child in root
        if _local(child.tag) == entry
        for loc in child
        if _local(loc.tag) == LOC and loc.text and loc.text.strip()
    )
    return kind, urls


def _local(tag: object) -> str:
    """An element's name without its namespace; ``""`` for a comment or an instruction."""
    return tag.rpartition("}")[2] if isinstance(tag, str) else ""


def read_sitemap(run: CareersRun, employer: str, url: str, rule: PostingRule) -> IndexResult:
    """The postings the sitemap at ``url`` lists, following an index one level down.

    A read that is not ``ok`` ends the source at once: the result is ``unreachable`` with the
    fetch status as cause (the postings already found are kept), and nothing more is sent for it.
    A child sitemap that is itself an index is not followed; an ``ok`` result, or an ``empty``
    one that would read as ``source_empty``, then says so with cause ``nested_index_skipped``.
    Otherwise an index whose children list no URL is ``empty`` (``source_empty``).

    Args:
        run: The careers run every read goes through.
        employer: The registry entry's name.
        url: The sitemap, or sitemap index, URL.
        rule: The employer kind's URL rule (:data:`RULES`).
    """
    fetched = run.get_sitemap(url)
    if not fetched.ok or fetched.body is None:
        return IndexResult(employer, (), IndexStatus.UNREACHABLE, fetched.status.value)
    parsed = parse_sitemap(fetched.body)
    if isinstance(parsed, str):
        return IndexResult(employer, (), IndexStatus.UNPARSEABLE, parsed)
    kind, listed = parsed
    if kind == URLSET:
        return _postings(employer, listed, rule, listed_any=bool(listed))
    urls: list[str] = []
    nested = False
    for child in listed:
        fetched = run.get_sitemap(child)
        if not fetched.ok or fetched.body is None:
            found = _refs(urls, rule)
            return IndexResult(employer, found, IndexStatus.UNREACHABLE, fetched.status.value)
        parsed = parse_sitemap(fetched.body)
        if isinstance(parsed, str):
            return IndexResult(employer, _refs(urls, rule), IndexStatus.UNPARSEABLE, parsed)
        child_kind, child_urls = parsed
        if child_kind == URLSET:
            urls.extend(child_urls)
        else:  # one level: an index inside an index is not followed, but it is named
            nested = True
    result = _postings(employer, urls, rule, listed_any=bool(urls))
    if nested and result.cause in (None, SOURCE_EMPTY):
        return IndexResult(employer, result.postings, result.status, NESTED_INDEX_SKIPPED)
    return result


def _refs(urls: Iterable[str], rule: PostingRule) -> tuple[PostingRef, ...]:
    return unique_postings(ref for url in urls if (ref := rule(url)) is not None)


def _postings(
    employer: str, urls: Iterable[str], rule: PostingRule, *, listed_any: bool
) -> IndexResult:
    refs = _refs(urls, rule)
    if refs:
        return IndexResult(employer, refs, IndexStatus.OK)
    cause = NO_POSTING_URLS if listed_any else SOURCE_EMPTY
    return IndexResult(employer, (), IndexStatus.EMPTY, cause)


# --------------------------------------------------------------------------- per-kind rules


def _segments(url: str) -> list[str] | None:
    """The non-empty path segments of an ``https://`` URL; ``None`` for any other URL."""
    if not url.startswith(HTTPS_PREFIX):
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    return [segment for segment in path.split("/") if segment]


def _after(segments: list[str], names: frozenset[str]) -> list[str] | None:
    """The segments after the first one named in ``names``, case-insensitively; else ``None``."""
    for index, segment in enumerate(segments):
        if segment.casefold() in names:
            return segments[index + 1 :]
    return None


def _posting(title: str, location: str | None, url: str) -> PostingRef | None:
    return PostingRef(title, location or None, url) if title else None


def phenom_posting(url: str) -> PostingRef | None:
    """``…/job/<id>/<Title-Slug>``: the title from the slug, the location unknown."""
    segments = _segments(url)
    rest = None if segments is None else _after(segments, frozenset({JOB_SEGMENT}))
    if rest is None or len(rest) < 2:
        return None
    return _posting(deslug(rest[1]), None, url)


def workday_posting(url: str) -> PostingRef | None:
    """``…/job/<Location>/<Title-Slug>_<Requisition>``: title and location from the path."""
    segments = _segments(url)
    rest = None if segments is None else _after(segments, frozenset({JOB_SEGMENT}))
    if not rest:
        return None
    slug = rest[1] if len(rest) >= 2 else rest[0]
    head, separator, tail = slug.rpartition("_")
    if separator and head and any(character.isdigit() for character in tail):
        slug = head
    location = deslug(rest[0]) if len(rest) >= 2 else None
    return _posting(deslug(slug), location, url)


def successfactors_posting(url: str) -> PostingRef | None:
    """``…/job/<Title-Slug>/<id>/``: the title from the slug, the location unknown."""
    segments = _segments(url)
    rest = None if segments is None else _after(segments, frozenset({JOB_SEGMENT}))
    if not rest:
        return None
    return _posting(deslug(rest[0]), None, url)


def generic_posting(url: str) -> PostingRef | None:
    """Any URL under a ``job`` or ``jobs`` segment: the title from its last segment."""
    segments = _segments(url)
    rest = None if segments is None else _after(segments, GENERIC_SEGMENTS)
    if not rest:
        return None
    return _posting(deslug(rest[-1]), None, url)


RULES: Final = MappingProxyType(
    {
        AtsKind.PHENOM: phenom_posting,
        AtsKind.WORKDAY: workday_posting,
        AtsKind.SUCCESSFACTORS: successfactors_posting,
        AtsKind.GENERIC: generic_posting,
    }
)
"""Each sitemap-read kind's URL rule."""
