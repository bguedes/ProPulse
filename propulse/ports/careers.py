"""The careers fetcher's port: read-only GETs of declared employer hosts (ADR-0010, story 8.2).

A :class:`CareersFetcher` opens one :class:`CareersRun` per run. A run refuses every host outside
:meth:`CareersFetcher.permitted_hosts`, obeys ``robots.txt``, spaces and caps its requests per
host, and writes one audit entry when it ends, even when it raised. It returns raw bodies with a
named status and parses nothing. Its one request that is not a GET is the Workday ``/wday/cxs``
search, ADR-0010's named exception (story 8.3a).
"""

from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Protocol

from propulse.domain.careers import FetchResult, HostTally, RobotsSitemaps


class CareersRun(Protocol):
    """One run's reads; every request it sends is a GET, but the Workday search's POST."""

    @property
    def tallies(self) -> Mapping[str, HostTally]:
        """Each host's requests and outcomes so far in this run, ``robots.txt`` included."""
        ...

    def get(self, url: str, *, accept: str | None = None) -> FetchResult:
        """Read ``url``.

        Args:
            url: An ``https://`` URL on a permitted host.
            accept: ``application/json`` to send it as the ``Accept`` header (story 8.4a); no
                other value, and no other header, may be sent.

        Returns:
            The body with status ``ok``, or the named reason there is none; never raises for a
            refused host, a ``robots.txt`` rule, the cap, a redirect, an HTTP or network error.

        Raises:
            ValueError: ``accept`` is another value; nothing is sent.
        """
        ...

    def get_sitemap(self, url: str) -> FetchResult:
        """Read the sitemap at ``url``, from the one-day cache when it is fresh.

        A stale entry is revalidated with a conditional GET; a ``304`` serves it again.

        Args:
            url: An ``https://`` sitemap URL on a permitted host.

        Returns:
            As :meth:`get`, with ``from_cache`` set when the body came from the cache.
        """
        ...

    def robots_sitemaps(self, host: str) -> RobotsSitemaps:
        """The ``Sitemap:`` URLs ``host``'s ``robots.txt`` lists (story 8.6b), unchecked.

        The ``robots.txt`` is read on the host's first contact in this run, as before any read,
        and counts toward the cap; a later read reuses it.

        Args:
            host: A permitted host.

        Returns:
            The URLs, in order (empty when it lists none, or answered a 4xx), or why the
            ``robots.txt`` was not read: the host not permitted, unavailable, a ``Crawl-delay``
            too long, the cap reached.
        """
        ...

    def post_workday_search(
        self, host: str, tenant: str, site: str, text: str, offset: int
    ) -> FetchResult:
        """POST one page of Workday's ``/wday/cxs`` search: ADR-0010's one non-GET exception.

        Undocumented and fragile. The run builds the URL,
        ``https://<host>/wday/cxs/<tenant>/<site>/jobs``, and the fixed JSON body
        ``{"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": text}``; it sends
        nothing unless the registry declares ``host``, ``tenant`` and ``site`` together for one
        Workday employer. ``robots.txt``, spacing, the cap and the audit apply as for a GET, and
        a redirect is never followed.

        Args:
            host: The registry Workday tenant host.
            tenant: Its tenant.
            site: One of its career sites.
            text: The search text, at most 200 printable characters.
            offset: The page's first posting: 0, 20, 40, 60 or 80.

        Returns:
            As :meth:`get`; ``host_refused`` for an undeclared host, tenant or site.

        Raises:
            ValueError: ``text`` or ``offset`` is outside those bounds; nothing is sent.
        """
        ...


class CareersFetcher(Protocol):
    """Opens runs over the permitted careers hosts."""

    def permitted_hosts(self) -> frozenset[str]:
        """Every host a run may read: the registry's hosts and the public ATS API hosts."""
        ...

    def run(self, run_key: str) -> AbstractContextManager[CareersRun]:
        """Open a run; its audit entry is written when the context exits.

        Args:
            run_key: The run's key, 16 lowercase hex characters.

        Raises:
            ValueError: ``run_key`` is not 16 lowercase hex characters.
        """
        ...
