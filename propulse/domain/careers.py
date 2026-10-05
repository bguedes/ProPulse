"""What one read of an employer careers host came to, and what an index yielded (ADR-0010).

A :class:`FetchResult` is a raw body with a named :class:`FetchStatus`; nothing here parses a
sitemap or a posting. A :class:`HostTally` counts, for one host and one run, the requests sent
and the outcomes returned, for the run's audit entry. An :class:`IndexResult` is the list of
:class:`PostingRef` an employer's index yielded, with a named :class:`IndexStatus` (story 8.3a).
A :class:`HealthObservation` is what one index or detail read says about a careers source's
health (story 8.5): ``ok``, or ``degraded`` with a named cause when the source answered and
nothing usable came of it (:func:`health_of`, :func:`detail_health`). Nothing here fetches.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, unique
from types import MappingProxyType
from typing import Final

from propulse.domain.postings import POSTING_NOT_LISTED, ReadStatus


@unique
class FetchStatus(StrEnum):
    """How one read ended; only ``ok`` carries a body."""

    OK = "ok"
    HOST_REFUSED = "host_refused"
    """The host is not a permitted careers host, or the URL is not ``https://``."""
    ROBOTS_DISALLOWED = "robots_disallowed"
    ROBOTS_UNAVAILABLE = "robots_unavailable"
    """``robots.txt`` answered 5xx or 429, or could not be read: the host is closed this run."""
    CAP_REACHED = "cap_reached"
    REDIRECT_REFUSED = "redirect_refused"
    HTTP_ERROR = "http_error"
    NETWORK_ERROR = "network_error"
    TOO_LARGE = "too_large"


ROBOTS_HOST_REFUSED: Final = "host_refused"
ROBOTS_UNAVAILABLE: Final = "robots_unavailable"
ROBOTS_CRAWL_DELAY_TOO_LONG: Final = "robots_crawl_delay_too_long"
ROBOTS_CAP_REACHED: Final = "cap_reached"


@dataclass(frozen=True)
class RobotsSitemaps:
    """What a host's ``robots.txt`` lists as sitemaps, read in a run (story 8.6b).

    Attributes:
        sitemaps: The ``Sitemap:`` URLs, in order, unchecked; empty when it lists none, when it
            answered a 4xx, or when it could not be read.
        cause: ``None`` when it was read; otherwise why not: ``host_refused`` (the host is not
            permitted), ``robots_unavailable`` (a 5xx, a 429, no answer),
            ``robots_crawl_delay_too_long`` or ``cap_reached``.
    """

    sitemaps: tuple[str, ...] = ()
    cause: str | None = None

    @property
    def read(self) -> bool:
        """Whether the ``robots.txt`` was read."""
        return self.cause is None


_NO_OUTCOMES: Final[Mapping[FetchStatus, int]] = MappingProxyType({})


@dataclass(frozen=True)
class FetchResult:
    """One read.

    Attributes:
        url: The URL asked for.
        status: How it ended.
        body: The raw body when ``status`` is ``ok``; ``None`` otherwise.
        final_url: The URL the body came from, after any redirect; ``None`` without a response.
        content_type: The response's ``Content-Type``, if any.
        http_status: The last HTTP status received, if any (the code of an ``http_error``).
        from_cache: Whether the body came from the sitemap cache.
        retry_after: The response's ``Retry-After`` header, as sent, if any (story 8.6a).
    """

    url: str
    status: FetchStatus
    body: bytes | None = None
    final_url: str | None = None
    content_type: str | None = None
    http_status: int | None = None
    from_cache: bool = False
    retry_after: str | None = None

    @property
    def ok(self) -> bool:
        """Whether a body was read."""
        return self.status is FetchStatus.OK


@dataclass(frozen=True)
class HostTally:
    """One host's requests and outcomes in one run.

    Attributes:
        host: The host.
        requests: Requests sent to it, ``robots.txt`` included.
        outcomes: How many reads ended with each status.
    """

    host: str
    requests: int = 0
    outcomes: Mapping[FetchStatus, int] = field(default=_NO_OUTCOMES)

    def with_request(self) -> "HostTally":
        """This tally with one more request sent."""
        return HostTally(self.host, self.requests + 1, self.outcomes)

    def with_outcome(self, status: FetchStatus) -> "HostTally":
        """This tally with one more read ended in ``status``."""
        counts = {**self.outcomes, status: self.outcomes.get(status, 0) + 1}
        return HostTally(self.host, self.requests, MappingProxyType(counts))

    def as_detail(self) -> dict[str, object]:
        """The tally as JSON for the audit row: requests and outcome counts by status."""
        outcomes = {status.value: count for status, count in sorted(self.outcomes.items())}
        return {"requests": self.requests, "outcomes": outcomes}


# --------------------------------------------------------------------------- indexes (8.3a)

NO_POSTING_URLS: Final = "no_posting_urls"
"""A source listed URLs, and none of them was a posting: a reader that may have broken."""
SOURCE_EMPTY: Final = "source_empty"
"""A source listed nothing at all: an employer with no opening, a quiet morning."""
TRUNCATED: Final = "truncated"
"""A Workday search stopped at its page limit before reaching ``total``."""
INVALID_XML: Final = "invalid_xml"
"""A sitemap that is not XML, or that defusedxml refused (entities, DTD)."""
NOT_A_SITEMAP: Final = "not_a_sitemap"
"""XML whose root is neither ``urlset`` nor ``sitemapindex``."""
INVALID_JSON: Final = "invalid_json"
WRONG_SHAPE: Final = "wrong_shape"
"""JSON that is not the documented shape, or whose every posting lacks a title or a URL."""
NESTED_INDEX_SKIPPED: Final = "nested_index_skipped"
"""A sitemap index listed another index, which is not followed (one level only)."""
NOT_REGISTERED: Final = "not_registered"
"""A Workday search asked for an employer, tenant or site the registry does not declare."""
NO_PARSED_POSTINGS: Final = "no_parsed_postings"
"""A Workday search announced ``total > 0`` and no listed job read as a posting (story 8.5)."""
POSTING_UNPARSEABLE: Final = "posting_unparseable"
"""Candidates' postings of one employer answered ``unparseable``, :data:`DETAIL_STREAK` distinct
ones in a row (story 8.5)."""
DETAIL_STREAK: Final = 2
"""Distinct postings read ``unparseable`` in a row before an employer's detail is degraded."""


@unique
class IndexStatus(StrEnum):
    """How reading an employer's posting index ended."""

    OK = "ok"
    EMPTY = "empty"
    """No posting; ``cause`` says whether the source was empty or yielded nothing parseable."""
    UNREACHABLE = "unreachable"
    """A read was refused or failed; ``cause`` is its fetch status."""
    UNPARSEABLE = "unparseable"


@dataclass(frozen=True)
class PostingRef:
    """One posting an employer lists: what an index says, before the posting is read (8.4).

    Attributes:
        title: The posting's title, de-slugged when it came from a URL.
        location: The location, when the source gives it; ``None`` otherwise.
        url: The posting's public URL on the employer's site.
    """

    title: str
    location: str | None
    url: str


@dataclass(frozen=True)
class IndexResult:
    """What one employer's index (or one of its sources) yielded.

    Attributes:
        employer: The registry entry's name.
        postings: The postings found, in source order, one per URL.
        status: How the read ended.
        cause: The named reason for a status other than ``ok``, or ``truncated``; else ``None``.
    """

    employer: str
    postings: tuple[PostingRef, ...]
    status: IndexStatus
    cause: str | None = None

    @property
    def degraded(self) -> bool:
        """Whether a source answered and nothing usable came of it (8.5 turns it ``degraded``)."""
        return self.status is IndexStatus.UNPARSEABLE or (
            self.status is IndexStatus.EMPTY and self.cause == NO_POSTING_URLS
        )


def unique_postings(postings: Iterable[PostingRef]) -> tuple[PostingRef, ...]:
    """``postings`` in order, the first of each URL only."""
    seen: set[str] = set()
    kept: list[PostingRef] = []
    for posting in postings:
        if posting.url not in seen:
            seen.add(posting.url)
            kept.append(posting)
    return tuple(kept)


def _severity(result: IndexResult) -> int:
    """Higher is worse; a genuinely empty source is the quietest outcome of all."""
    if result.status is IndexStatus.UNPARSEABLE:
        return 4
    if result.status is IndexStatus.UNREACHABLE:
        return 3
    if result.status is IndexStatus.EMPTY:
        return 2 if result.cause == NO_POSTING_URLS else 0
    return 1


def merge_index_results(employer: str, results: tuple[IndexResult, ...]) -> IndexResult:
    """One employer's result from its sources' results: every posting, the worst outcome.

    Postings are kept in order, one per URL. The status and cause are those of the worst source
    (unparseable, then unreachable, then a source with URLs but no posting), so one broken source
    is never hidden by another's postings; postings found elsewhere are still returned. Without a
    problem, the result is ``ok`` when there are postings (a source's cause, ``truncated``
    first, carried over) and
    ``empty`` otherwise.

    Args:
        employer: The registry entry's name.
        results: Its sources' results, at least one.

    Raises:
        ValueError: ``results`` is empty.
    """
    if not results:
        raise ValueError("an employer's index merges at least one source")
    postings = unique_postings(posting for result in results for posting in result.postings)
    worst = max(results, key=_severity)
    if _severity(worst) > 1:
        return IndexResult(employer, postings, worst.status, worst.cause)
    if postings:
        causes = [r.cause for r in results if r.status is IndexStatus.OK and r.cause]
        cause = TRUNCATED if TRUNCATED in causes else next(iter(causes), None)
        return IndexResult(employer, postings, IndexStatus.OK, cause)
    return IndexResult(employer, (), IndexStatus.EMPTY, worst.cause or SOURCE_EMPTY)


# --------------------------------------------------------------------------- health (8.5)


@unique
class HealthSource(StrEnum):
    """Which careers source of an employer a health observation is about."""

    SITEMAP = "sitemap"
    BOARD = "board"
    CXS = "cxs"
    """Workday's ``/wday/cxs`` search: undocumented and fragile."""
    DETAIL = "detail"
    """A candidate's posting read."""


@unique
class HealthStatus(StrEnum):
    """A source's health: ``degraded`` when it answered and nothing usable came of it."""

    OK = "ok"
    DEGRADED = "degraded"


type Health = tuple[HealthStatus, str | None]
"""A status and, when ``degraded``, its named cause."""


@dataclass(frozen=True)
class HealthObservation:
    """One read's verdict on one employer's source, appended to ``careers_health``.

    Attributes:
        employer: The registry entry's name.
        source: Which of its sources was read.
        status: ``ok`` or ``degraded``.
        cause: The named cause of a ``degraded`` status; ``None`` when ``ok``.
        run_key: The careers run (or the resolution attempt) the read belongs to.
    """

    employer: str
    source: HealthSource
    status: HealthStatus
    cause: str | None
    run_key: str


@dataclass(frozen=True)
class DegradedSource:
    """An employer's source whose latest observation is ``degraded``.

    Attributes:
        employer: The registry entry's name.
        source: The degraded source.
        cause: The latest observation's cause.
        since: When the current degraded streak began (its first row's ``observed_at``).
    """

    employer: str
    source: HealthSource
    cause: str
    since: str


def health_of(result: IndexResult) -> Health | None:
    """What an index read says about its source's health; ``None`` when it says nothing.

    A source that answered and yielded nothing usable is ``degraded`` with its cause: an
    ``unparseable`` answer (``wrong_shape``, ``no_parsed_postings``, ``invalid_xml``...) or
    URLs none of which was a posting (``no_posting_urls``). A source that answered normally,
    postings or a genuinely empty list (``source_empty``), is ``ok``. An ``unreachable`` read
    (a refusal, ``robots.txt``, a timeout, an unregistered entry) is no observation at all: it
    neither raises nor clears a degraded source.
    """
    if result.status is IndexStatus.UNREACHABLE:
        return None
    if result.degraded:
        return HealthStatus.DEGRADED, result.cause or WRONG_SHAPE
    return HealthStatus.OK, None


def detail_health(status: ReadStatus, cause: str | None = None) -> Health | None:
    """What one posting read says about the detail source, before the streak rule.

    ``ok`` is ``ok``. ``unparseable`` counts toward ``degraded`` (``posting_unparseable``),
    which the pipeline records only after :data:`DETAIL_STREAK` distinct postings in a row;
    but ``posting_not_listed`` (a withdrawn posting) never counts. ``empty_description`` and
    ``unreachable`` are no observation.
    """
    if status is ReadStatus.UNPARSEABLE and cause != POSTING_NOT_LISTED:
        return HealthStatus.DEGRADED, POSTING_UNPARSEABLE
    if status is ReadStatus.OK:
        return HealthStatus.OK, None
    return None


@dataclass(frozen=True)
class HealthChange:
    """What appending one observation did to its source's streak.

    Attributes:
        opened: It is the first ``degraded`` row after an ``ok`` one, or none.
        recovered_since: When it is an ``ok`` row closing a degraded streak, when that streak
            began; ``None`` otherwise.
    """

    opened: bool = False
    recovered_since: str | None = None


def in_registry(sources: Iterable[DegradedSource], names: Iterable[str]) -> list[DegradedSource]:
    """The degraded sources whose employer is still a registry entry, in order.

    An entry removed or renamed in ``employers.toml`` is no longer read, so it never recovers:
    it is not reported.
    """
    live = frozenset(names)
    return [source for source in sources if source.employer in live]
