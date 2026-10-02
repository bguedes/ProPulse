"""What one read of an employer careers host came to, and what an index yielded (ADR-0010).

A :class:`FetchResult` is a raw body with a named :class:`FetchStatus`; nothing here parses a
sitemap or a posting. A :class:`HostTally` counts, for one host and one run, the requests sent
and the outcomes returned, for the run's audit entry. An :class:`IndexResult` is the list of
:class:`PostingRef` an employer's index yielded, with a named :class:`IndexStatus` (story 8.3a).
Nothing here fetches.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, unique
from types import MappingProxyType
from typing import Final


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
    """

    url: str
    status: FetchStatus
    body: bytes | None = None
    final_url: str | None = None
    content_type: str | None = None
    http_status: int | None = None
    from_cache: bool = False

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
