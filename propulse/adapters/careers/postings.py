"""A candidate's posting, read with the reader for its employer's ATS kind (ADR-0010, 8.4a).

:func:`read_posting` reads one :class:`~propulse.domain.resolution.Candidate` through the run
and returns a :class:`~propulse.domain.postings.PostingRead`; it never raises for what a site
answers. One reader per kind:

- ``phenom``, ``generic``: the candidate's page, its JSON-LD ``JobPosting`` (also inside
  ``@graph`` or a list) from ``<script type="application/ld+json">``: ``description`` (HTML)
  and ``url`` as the apply URL;
- ``workday``: ``GET https://<host>/wday/cxs/<tenant>/<site><externalPath>`` with
  ``Accept: application/json``, the path derived from the candidate URL
  ``https://<host>/[<locale>/]<site>/job/...``: ``jobPostingInfo.jobDescription`` and
  ``jobPostingInfo.externalUrl``, else the candidate URL;
- ``greenhouse``: ``GET https://boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>``, the id
  from the URL's ``/jobs/<id>`` or ``gh_jid``: ``content`` (HTML-escaped), ``absolute_url``;
- ``lever``: ``GET https://api.lever.co/v0/postings/<board>/<id>``, the id the segment after
  the board: ``descriptionPlain`` and each of ``lists`` (``text``, ``content``), ``applyUrl``;
- ``ashby``: the board's list again, the entry whose ``jobUrl`` is the candidate's once both
  are normalised (:func:`ashby_job_key`: no query, fragment, trailing ``/`` or trailing
  ``/application``, story 8.4c): ``descriptionHtml`` (else ``descriptionPlain``), ``applyUrl``;
- ``successfactors``: the JSON-LD when it reads, else the page's visible text (``<main>``, or
  ``<body>`` minus script, style, nav, header and footer).

A read that is not ``ok`` is ``unreachable`` with the fetch status; an answer that is not the
expected shape is ``unparseable`` with a named cause (``invalid_json``, ``wrong_shape``,
``no_job_posting``, ``no_posting_id``, ``posting_not_listed``); a posting with no text is
``empty_description``. The text is never logged here.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Final
from urllib.parse import parse_qs, quote, urlsplit

from propulse.adapters.careers.boards import ashby_url
from propulse.adapters.careers.fetcher import JSON_TYPE
from propulse.adapters.careers.html_text import (
    escaped_html_to_text,
    html_to_text,
    json_ld_blocks,
    page_text,
    tidy,
)
from propulse.domain.careers import INVALID_JSON, WRONG_SHAPE, FetchResult
from propulse.domain.employers import (
    GREENHOUSE_API_HOST,
    LEVER_API_HOST,
    AtsKind,
    Employer,
)
from propulse.domain.postings import (
    NO_JOB_POSTING,
    NO_POSTING_ID,
    POSTING_NOT_LISTED,
    PostingRead,
    ReadStatus,
    read_ok,
    read_unparseable,
    read_unreachable,
)
from propulse.domain.resolution import Candidate
from propulse.ports.careers import CareersRun

JSON_ERRORS: Final = (ValueError, RecursionError)
"""Not JSON, not UTF-8, or nested past the parser's depth."""
JOB_POSTING: Final = "JobPosting"
MAX_LD_DEPTH: Final = 8
"""How deep ``@graph`` and lists are searched for a ``JobPosting``."""
HTTPS: Final = "https"
WORKDAY_JOB_SEGMENT: Final = "job"
GREENHOUSE_ID_PARAM: Final = "gh_jid"
GREENHOUSE_JOBS_SEGMENT: Final = "jobs"
ASHBY_APPLICATION_SUFFIX: Final = "/application"
DEFAULT_CHARSET: Final = "utf-8"
_LEVER_ID: Final = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]*")
_CHARSET: Final = re.compile(r"charset=([\w.:-]+)", re.IGNORECASE)

type Reader = Callable[[CareersRun, Employer, Candidate], PostingRead]


# ------------------------------------------------------------------------------------- helpers


def _decode(fetched: FetchResult) -> str:
    """The body as text, in the charset its ``Content-Type`` names (UTF-8 by default)."""
    body = fetched.body or b""
    found = _CHARSET.search(fetched.content_type or "")
    charset = found.group(1) if found else DEFAULT_CHARSET
    try:
        return body.decode(charset, errors="replace")
    except LookupError:  # a charset Python does not know
        return body.decode(DEFAULT_CHARSET, errors="replace")


def _json(body: bytes) -> object | None:
    """The body as JSON, or ``None`` when it is not."""
    try:
        document: object = json.loads(body)
    except JSON_ERRORS:
        return None
    return document


def _string(value: object) -> str | None:
    """``value`` when it is a string, else ``None``."""
    return value if isinstance(value, str) else None


def _field(document: object, *path: str) -> object:
    """The value at ``path`` inside nested objects; ``None`` when any step is missing."""
    value = document
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _segments(url: str) -> tuple[str, ...]:
    """The non-empty path segments of an ``https://`` URL; none for any other URL."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ()
    if parts.scheme != HTTPS:
        return ()
    return tuple(segment for segment in parts.path.split("/") if segment)


def _get_json(
    run: CareersRun, candidate: Candidate, url: str, accept: str | None = None
) -> object | PostingRead:
    """``url`` read as JSON, or the read it comes to when it is not ``ok`` or not JSON."""
    fetched = run.get(url, accept=accept)
    if not fetched.ok or fetched.body is None:
        return read_unreachable(candidate.url, fetched.status.value)
    document = _json(fetched.body)
    if document is None:
        return read_unparseable(candidate.url, INVALID_JSON)
    return document


# ------------------------------------------------------------------------------------- JSON-LD


def _is_job_posting(kind: object) -> bool:
    """Whether a JSON-LD ``@type`` (a string or a list) names ``JobPosting``."""
    kinds = kind if isinstance(kind, list) else [kind]
    return any(
        isinstance(name, str) and re.split(r"[/:#]", name)[-1] == JOB_POSTING for name in kinds
    )


def job_postings(document: object, depth: int = 0) -> Iterator[Mapping[str, object]]:
    """Every ``JobPosting`` object in a JSON-LD document, in document order.

    Found at the top, in ``@graph``, in a list, or nested under any property (``mainEntity``),
    no deeper than :data:`MAX_LD_DEPTH`; a ``JobPosting``'s own properties are not searched.
    """
    if depth > MAX_LD_DEPTH:
        return
    if isinstance(document, list):
        for item in document:
            yield from job_postings(item, depth + 1)
        return
    if not isinstance(document, Mapping):
        return
    if _is_job_posting(document.get("@type")):
        yield document
        return
    for value in document.values():
        yield from job_postings(value, depth + 1)


def find_job_posting(document: object) -> Mapping[str, object] | None:
    """The first ``JobPosting`` object in a JSON-LD document (see :func:`job_postings`)."""
    return next(job_postings(document), None)


def read_json_ld(url: str, markup: str) -> PostingRead:
    """The read a page's JSON-LD ``JobPosting`` comes to.

    Every ``JobPosting`` of every block is looked at, in order: the first with text wins.

    Returns:
        ``ok`` with its ``description`` as text and its ``url`` as the apply URL;
        ``empty_description`` when ``JobPosting`` objects were found and none has text;
        ``unparseable`` (``invalid_json``) when none was found and a block was not JSON, else
        (``no_job_posting``).
    """
    broken = False
    found = False
    for block in json_ld_blocks(markup):
        document = _json(block.encode("utf-8"))
        if document is None:
            broken = True
            continue
        for posting in job_postings(document):
            found = True
            text = html_to_text(_string(posting.get("description")) or "")
            if text:
                return read_ok(url, text, _string(posting.get("url")), posting.get("datePosted"))
    if found:
        return read_ok(url, "", None)
    return read_unparseable(url, INVALID_JSON if broken else NO_JOB_POSTING)


# ------------------------------------------------------------------------------------- readers


def _read_page(run: CareersRun, candidate: Candidate) -> FetchResult:
    return run.get(candidate.url)


def read_phenom(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """A Phenom (or generic) posting page, through its JSON-LD ``JobPosting``."""
    fetched = _read_page(run, candidate)
    if not fetched.ok or fetched.body is None:
        return read_unreachable(candidate.url, fetched.status.value)
    return read_json_ld(candidate.url, _decode(fetched))


def read_successfactors(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """A SuccessFactors posting page: its JSON-LD when that reads, else its visible text.

    A page with neither a ``JobPosting`` nor any visible text no longer reads as a posting: it
    is the JSON-LD's ``unparseable`` (story 8.5), not an ``empty_description``.
    """
    fetched = _read_page(run, candidate)
    if not fetched.ok or fetched.body is None:
        return read_unreachable(candidate.url, fetched.status.value)
    markup = _decode(fetched)
    structured = read_json_ld(candidate.url, markup)
    if structured.description:
        return structured
    visible = read_ok(candidate.url, page_text(markup), None)
    if (
        visible.status is ReadStatus.EMPTY_DESCRIPTION
        and structured.status is ReadStatus.UNPARSEABLE
    ):
        return structured
    return visible


def workday_posting_url(employer: Employer, url: str) -> str | None:
    """The ``/wday/cxs`` JSON URL of a Workday posting, from its public URL.

    ``https://<host>/[<locale>/]<site>/job/<...>`` becomes
    ``https://<host>/wday/cxs/<tenant>/<site>/job/<...>``; ``None`` unless the host is the
    entry's and the site one it declares.
    """
    host, tenant = employer.host, employer.tenant
    if not host or not tenant:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != HTTPS or (parts.hostname or "").casefold() != host.casefold():
        return None
    segments = tuple(segment for segment in parts.path.split("/") if segment)
    if WORKDAY_JOB_SEGMENT not in segments:
        return None
    at = segments.index(WORKDAY_JOB_SEGMENT)
    rest = segments[at:]
    if at == 0 or segments[at - 1] not in employer.sites or len(rest) < 2:  # noqa: PLR2004
        return None
    site = segments[at - 1]
    prefix = f"https://{host.casefold()}/wday/cxs/{quote(tenant, safe='')}/{quote(site, safe='')}"
    return f"{prefix}/{'/'.join(rest)}"


def read_workday(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """A Workday posting, through its ``/wday/cxs`` JSON."""
    target = workday_posting_url(employer, candidate.url)
    if target is None:
        return read_unparseable(candidate.url, NO_POSTING_ID)
    document = _get_json(run, candidate, target, JSON_TYPE)
    if isinstance(document, PostingRead):
        return document
    description = _string(_field(document, "jobPostingInfo", "jobDescription"))
    if description is None:
        return read_unparseable(candidate.url, WRONG_SHAPE)
    apply_url = _string(_field(document, "jobPostingInfo", "externalUrl"))
    published = _field(document, "jobPostingInfo", "startDate")
    return read_ok(candidate.url, html_to_text(description), apply_url, published)


def greenhouse_job_id(url: str) -> str | None:
    """A Greenhouse job's id: the URL's ``gh_jid``, or the digits after ``/jobs/``."""
    try:
        query = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    for value in query.get(GREENHOUSE_ID_PARAM, []):
        if value.isascii() and value.isdigit():
            return value
    segments = _segments(url)
    for at, segment in enumerate(segments[:-1]):
        job_id = segments[at + 1]
        if segment == GREENHOUSE_JOBS_SEGMENT and job_id.isascii() and job_id.isdigit():
            return job_id
    return None


def read_greenhouse(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """A Greenhouse job, through the public job board API."""
    job_id = greenhouse_job_id(candidate.url)
    if job_id is None or not employer.board:
        return read_unparseable(candidate.url, NO_POSTING_ID)
    board = quote(employer.board, safe="")
    target = f"https://{GREENHOUSE_API_HOST}/v1/boards/{board}/jobs/{job_id}"
    document = _get_json(run, candidate, target)
    if isinstance(document, PostingRead):
        return document
    content = _string(_field(document, "content"))
    if content is None:
        return read_unparseable(candidate.url, WRONG_SHAPE)
    apply_url = _string(_field(document, "absolute_url"))
    published = _field(document, "first_published")
    return read_ok(candidate.url, escaped_html_to_text(content), apply_url, published)


def lever_posting_id(employer: Employer, url: str) -> str | None:
    """A Lever posting's id: the path segment after the entry's board."""
    segments = _segments(url)
    if not employer.board or len(segments) < 2 or segments[0] != employer.board:  # noqa: PLR2004
        return None
    posting = segments[1]
    return posting if _LEVER_ID.fullmatch(posting) else None


def _lever_lists(document: object) -> str:
    """Lever's ``lists``: each heading, then its items as text."""
    lists = _field(document, "lists")
    if not isinstance(lists, list):
        return ""
    parts: list[str] = []
    for entry in lists:
        heading = _string(_field(entry, "text")) or ""
        items = html_to_text(_string(_field(entry, "content")) or "")
        parts.append("\n".join(part for part in (heading.strip(), items) if part))
    return "\n\n".join(part for part in parts if part)


def read_lever(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """A Lever posting, through the public postings API."""
    posting_id = lever_posting_id(employer, candidate.url)
    if posting_id is None or not employer.board:
        return read_unparseable(candidate.url, NO_POSTING_ID)
    board = quote(employer.board, safe="")
    target = f"https://{LEVER_API_HOST}/v0/postings/{board}/{posting_id}"
    document = _get_json(run, candidate, target)
    if isinstance(document, PostingRead):
        return document
    plain = _string(_field(document, "descriptionPlain"))
    if not isinstance(document, Mapping) or (plain is None and "lists" not in document):
        return read_unparseable(candidate.url, WRONG_SHAPE)
    text = "\n\n".join(part for part in (tidy(plain or ""), _lever_lists(document)) if part)
    published = _field(document, "createdAt")
    return read_ok(candidate.url, text, _string(_field(document, "applyUrl")), published)


def ashby_job_key(url: str) -> str | None:
    """An Ashby job URL as compared, or ``None`` when it is not a URL.

    Scheme and host lower-cased, without query or fragment, then without a trailing ``/`` and
    a trailing ``/application``.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if not parts.scheme or not parts.netloc:
        return None
    path = parts.path.rstrip("/").removesuffix(ASHBY_APPLICATION_SUFFIX).rstrip("/")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}"


def read_ashby(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """An Ashby job, found again in the board's public list by its ``jobUrl``.

    Both URLs are compared by :func:`ashby_job_key`, so a pasted link carrying a query, a
    fragment, a trailing ``/`` or ``/application`` still finds its job (story 8.4c).
    """
    if not employer.board:
        return read_unparseable(candidate.url, NO_POSTING_ID)
    document = _get_json(run, candidate, ashby_url(employer.board))
    if isinstance(document, PostingRead):
        return document
    jobs = _field(document, "jobs")
    if not isinstance(jobs, list):
        return read_unparseable(candidate.url, WRONG_SHAPE)
    wanted = ashby_job_key(candidate.url)
    job = next(
        (j for j in jobs if wanted is not None and _job_key(_field(j, "jobUrl")) == wanted), None
    )
    if job is None:
        return read_unparseable(candidate.url, POSTING_NOT_LISTED)
    markup = _string(_field(job, "descriptionHtml"))
    text = html_to_text(markup) if markup else tidy(_string(_field(job, "descriptionPlain")) or "")
    published = _field(job, "publishedAt")
    return read_ok(candidate.url, text, _string(_field(job, "applyUrl")), published)


def _job_key(value: object) -> str | None:
    """:func:`ashby_job_key` of ``value`` when it is a string."""
    text = _string(value)
    return None if text is None else ashby_job_key(text)


READERS: Final[Mapping[AtsKind, Reader]] = MappingProxyType(
    {
        AtsKind.PHENOM: read_phenom,
        AtsKind.GENERIC: read_phenom,
        AtsKind.SUCCESSFACTORS: read_successfactors,
        AtsKind.WORKDAY: read_workday,
        AtsKind.GREENHOUSE: read_greenhouse,
        AtsKind.LEVER: read_lever,
        AtsKind.ASHBY: read_ashby,
    }
)
"""The reader of each ATS kind."""


def read_posting(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
    """Read ``candidate``'s posting with the reader for ``employer``'s kind.

    Args:
        run: The careers run every request goes through.
        employer: The candidate's registry entry.
        candidate: The candidate to read (the top one, story 8.4a).

    Returns:
        The read: ``ok``, ``unreachable``, ``unparseable`` or ``empty_description``.
    """
    return READERS[employer.kind](run, employer, candidate)
