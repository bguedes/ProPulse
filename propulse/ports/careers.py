"""The careers fetcher's port: read-only GETs of declared employer hosts (ADR-0010, story 8.2).

A :class:`CareersFetcher` opens one :class:`CareersRun` per run. A run refuses every host outside
:meth:`CareersFetcher.permitted_hosts`, obeys ``robots.txt``, spaces and caps its requests per
host, and writes one audit entry when it ends, even when it raised. It returns raw bodies with a
named status and parses nothing.
"""

from contextlib import AbstractContextManager
from typing import Protocol

from propulse.domain.careers import FetchResult


class CareersRun(Protocol):
    """One run's reads; every request it sends is a GET."""

    def get(self, url: str) -> FetchResult:
        """Read ``url``.

        Args:
            url: An ``https://`` URL on a permitted host.

        Returns:
            The body with status ``ok``, or the named reason there is none; never raises for a
            refused host, a ``robots.txt`` rule, the cap, a redirect, an HTTP or network error.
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
