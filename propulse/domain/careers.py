"""What one read of an employer careers host came to (ADR-0010, story 8.2).

A :class:`FetchResult` is a raw body with a named :class:`FetchStatus`; nothing here parses a
sitemap or a posting. A :class:`HostTally` counts, for one host and one run, the requests sent
and the outcomes returned, for the run's audit entry. Nothing here fetches.
"""

from collections.abc import Mapping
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
