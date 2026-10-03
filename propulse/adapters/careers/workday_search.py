"""Workday's ``/wday/cxs`` search: undocumented and fragile (ADR-0010's one exception, 8.3a).

Workday career sites answer their own front end through ``POST /wday/cxs/<tenant>/<site>/jobs``.
No GET variant exists, and Workday documents none of it: the endpoint can change without
notice. ADR-0010 allows it only for registry Workday tenants, because Workday caps its sitemaps
at 100 postings. When it breaks, it must break loudly, into ``unparseable``, never into a quiet
empty list; the Workday sitemap (:mod:`.sitemaps`) and then the paste stay behind it. A page
that lists jobs none of which reads (no title, no ``externalPath``), on any page, or a search
that announces ``total > 0`` and lists no job at all, is ``unparseable`` with cause
``no_parsed_postings``, which story 8.5 records as the ``cxs`` source ``degraded``.

:func:`search` pages through one site's results, 20 at a time, up to the ``total`` the first
page announces or five pages, whichever comes first; five full pages short of ``total`` is
``ok`` with cause ``truncated``. Each page is a :class:`PostingRef` per
``jobPostings[].{title, locationsText, externalPath}``, its URL
``https://<host>/<site><externalPath>``. The run builds the request itself
(``CareersRun.post_workday_search``); this module never names a path or a body.
"""

import json
from collections.abc import Mapping
from typing import Final

from propulse.adapters.careers.fetcher import MAX_SEARCH_TEXT, WORKDAY_MAX_PAGES, WORKDAY_PAGE_SIZE
from propulse.domain.careers import (
    INVALID_JSON,
    NO_PARSED_POSTINGS,
    NOT_REGISTERED,
    SOURCE_EMPTY,
    TRUNCATED,
    WRONG_SHAPE,
    IndexResult,
    IndexStatus,
    PostingRef,
    unique_postings,
)
from propulse.domain.employers import AtsKind, Employer
from propulse.ports.careers import CareersRun

JSON_ERRORS: Final = (ValueError, RecursionError)

type Page = tuple[int, int, tuple[PostingRef, ...]]
"""A page's announced ``total``, how many postings it listed, and those that read."""


def search_text(text: str) -> str:
    """``text`` as the run accepts it: one line of printable characters, at most 200."""
    printable = "".join(c if c.isprintable() else " " for c in text)
    return " ".join(printable.split())[:MAX_SEARCH_TEXT].rstrip()


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(value.split()) or None


def _posting(job: object, host: str, site: str) -> PostingRef | None:
    if not isinstance(job, Mapping):
        return None
    title = _text(job.get("title"))
    path = job.get("externalPath")
    if title is None or not isinstance(path, str) or not path.startswith("/"):
        return None
    if path.startswith("//") or not path.isprintable() or " " in path:
        return None
    return PostingRef(title, _text(job.get("locationsText")), f"https://{host}/{site}{path}")


def parse_page(body: bytes, host: str, site: str) -> Page | str:
    """A search answer's ``total``, its posting count and postings, or why it is unparseable."""
    try:
        document: object = json.loads(body)
    except JSON_ERRORS:
        return INVALID_JSON
    if not isinstance(document, Mapping):
        return WRONG_SHAPE
    total = document.get("total")
    jobs = document.get("jobPostings")
    if isinstance(total, bool) or not isinstance(total, int) or not isinstance(jobs, list):
        return WRONG_SHAPE
    refs = tuple(ref for job in jobs if (ref := _posting(job, host, site)) is not None)
    return total, len(jobs), refs


def search(run: CareersRun, employer: Employer, site: str, text: str) -> IndexResult:
    """The postings one registry Workday site returns for ``text``.

    Args:
        run: The careers run every page goes through.
        employer: A ``workday`` registry entry.
        site: One of its declared career sites.
        text: The search text; reduced to one printable line of at most 200 characters.

    Returns:
        ``ok`` with the postings (cause ``truncated`` when five pages did not reach ``total``);
        ``empty`` when the search finds nothing; ``unreachable`` with the fetch status when a
        page is not ``ok``, and no further page is asked; ``unparseable`` when an answer is not
        the expected shape, or (``no_parsed_postings``) when a page lists jobs none of which
        reads, or the search announces ``total > 0`` and lists none. An entry that is not
        Workday, or a site it does not declare, is ``unreachable`` (``not_registered``) and
        nothing is sent.
    """
    host, tenant = employer.host, employer.tenant
    if employer.kind is not AtsKind.WORKDAY or not host or not tenant or site not in employer.sites:
        return IndexResult(employer.name, (), IndexStatus.UNREACHABLE, NOT_REGISTERED)
    query = search_text(text)
    if not query:  # an empty search would list every posting: nothing is sent
        return IndexResult(employer.name, (), IndexStatus.EMPTY, SOURCE_EMPTY)
    found: list[PostingRef] = []
    total: int | None = None
    for page in range(WORKDAY_MAX_PAGES):
        offset = page * WORKDAY_PAGE_SIZE
        fetched = run.post_workday_search(host, tenant, site, query, offset)
        if not fetched.ok or fetched.body is None:
            status = fetched.status.value
            return IndexResult(
                employer.name, unique_postings(found), IndexStatus.UNREACHABLE, status
            )
        parsed = parse_page(fetched.body, host, site)
        if isinstance(parsed, str):
            return IndexResult(
                employer.name, unique_postings(found), IndexStatus.UNPARSEABLE, parsed
            )
        page_total, listed, refs = parsed
        total = page_total if total is None else total  # later pages may announce 0
        if listed and not refs:  # a changed shape, on any page: no further page is asked
            return IndexResult(
                employer.name, unique_postings(found), IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS
            )
        found.extend(refs)
        if offset + WORKDAY_PAGE_SIZE >= total or listed < WORKDAY_PAGE_SIZE:
            return _done(employer.name, unique_postings(found), None, total)
    return _done(employer.name, unique_postings(found), TRUNCATED, total or 0)


def _done(
    employer: str, postings: tuple[PostingRef, ...], cause: str | None, total: int
) -> IndexResult:
    """The search's result; ``total > 0`` with no posting is a reader that broke."""
    if not postings:
        if total > 0:
            return IndexResult(employer, (), IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS)
        return IndexResult(employer, (), IndexStatus.EMPTY, SOURCE_EMPTY)
    return IndexResult(employer, postings, IndexStatus.OK, cause)
