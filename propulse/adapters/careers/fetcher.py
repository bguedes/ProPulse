"""The careers fetcher: GET only, declared hosts only, what is published only (ADR-0010, 8.2).

:class:`HttpCareersFetcher` opens one :class:`HttpCareersRun` per run. A run:

- refuses, without sending anything, a URL that is not ``https://`` on a permitted host (the
  registry's hosts plus the public ATS API hosts), and any job board by name (``job_board_of``);
- reads each host's ``robots.txt`` on first contact and obeys it (:mod:`.robots`);
- spaces two requests to one host by ``min_interval_seconds``, or by a larger ``Crawl-delay``,
  and caps them at ``max_requests_per_host``, ``robots.txt`` included; two hosts never wait on
  each other;
- follows at most three redirects by hand, each only to an ``https://`` permitted host whose
  ``robots.txt`` allows it, and otherwise answers ``redirect_refused``; a ``robots.txt`` read
  follows a redirect only to ``/robots.txt`` on a permitted host, and otherwise the host's
  ``robots.txt`` is unavailable for the run;
- serves sitemaps from the one-day cache (:mod:`.cache`), revalidating a stale one with a
  conditional GET;
- writes one ``careers.fetch.run`` audit entry when it ends, even when it raised.

Each request goes through a fresh ``httpx.Client`` built with ``trust_env=False`` and
``follow_redirects=False``, so no proxy or ``.netrc`` is honoured and no cookie outlives its
response. No ``Authorization`` or ``Cookie`` header is ever set. Bodies are returned raw and
never logged; nothing is parsed here.
"""

import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from urllib.parse import urljoin, urlsplit

import httpx

from propulse import observability
from propulse.adapters.careers.cache import CachedSitemap, SitemapCache, validator_or_none
from propulse.adapters.careers.robots import ROBOTS_PATH, UNAVAILABLE, RobotsPolicy, policy_for
from propulse.config.careers import CareersConfig
from propulse.domain.careers import FetchResult, FetchStatus, HostTally
from propulse.domain.components import Component
from propulse.domain.employers import EmployerRegistry
from propulse.domain.job_boards import job_board_of
from propulse.ports.careers import CareersFetcher, CareersRun

type Clock = Callable[[], float]
type Pause = Callable[[float], None]
type WallClock = Callable[[], datetime]

RUN_EVENT: Final = "careers.fetch.run"
CACHE_SUBDIR: Final = Path("cache") / "careers"
HTTPS: Final = "https"
HTTPS_PORT: Final = 443
MAX_REDIRECTS: Final = 3
REDIRECT_CODES: Final = frozenset({301, 302, 303, 307, 308})
NOT_MODIFIED: Final = 304
RUN_KEY_PATTERN: Final = re.compile(r"[0-9a-f]{16}")
MAX_PAYLOAD_TEXT: Final = 200
UNKNOWN_HOST: Final = "-"
STATUS_OK: Final = "ok"
STATUS_RAISED: Final = "raised"
SEND_ERRORS: Final = (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError)
"""A timeout, a refused or reset connection, an undecodable body, an unusable URL."""


def user_agent(version: str) -> str:
    """The honest user agent every request carries, naming ProPulse and what it does."""
    return f"ProPulse/{version} (personal job-search assistant; read-only)"


def careers_cache_dir(data_dir: Path) -> Path:
    """``<data_dir>/cache/careers``: where cached sitemaps live."""
    return data_dir / CACHE_SUBDIR


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class _Response:
    """What one request brought back; ``body`` is read for a 2xx only."""

    url: str
    status: int
    body: bytes | None
    content_type: str | None
    location: str | None
    etag: str | None
    last_modified: str | None


@dataclass(frozen=True)
class _Outcome:
    """A read's result, with the last response when one came back."""

    result: FetchResult
    response: _Response | None = None


class HttpCareersFetcher:
    """Opens runs over the permitted careers hosts; implements ``CareersFetcher``."""

    def __init__(
        self,
        registry: EmployerRegistry,
        config: CareersConfig,
        cache_dir: Path,
        *,
        version: str,
        transport: httpx.BaseTransport | None = None,
        clock: Clock = time.monotonic,
        pause: Pause = time.sleep,
        now: WallClock = _utc_now,
    ) -> None:
        """Bind the fetcher.

        Args:
            registry: The validated employer registry; its hosts are the only ones read.
            config: The request discipline (``careers.toml``).
            cache_dir: The sitemap cache's directory, :func:`careers_cache_dir` of the data
                directory; created on the first write.
            version: ProPulse's version, named in the user agent.
            transport: The HTTP transport; the network by default, a fake in tests.
            clock: A monotonic clock, in seconds, for the spacing.
            pause: Waits, in seconds, between two requests to one host.
            now: The timezone-aware wall clock, for the cache's freshness.
        """
        self._hosts = frozenset(h for h in registry.permitted_hosts if job_board_of(h) is None)
        self._config = config
        self._cache = SitemapCache(cache_dir)
        self._agent = user_agent(version)
        self._transport = transport
        self._clock = clock
        self._pause = pause
        self._now = now

    def permitted_hosts(self) -> frozenset[str]:
        """Every host a run may read: the registry's hosts and the public ATS API hosts."""
        return self._hosts

    @contextmanager
    def run(self, run_key: str) -> Iterator["HttpCareersRun"]:
        """Open a run; its audit entry is written when the context exits, even on an error.

        Raises:
            ValueError: ``run_key`` is not 16 lowercase hex characters; nothing is sent.
        """
        if RUN_KEY_PATTERN.fullmatch(run_key) is None:
            raise ValueError("a careers run key is 16 lowercase hex characters")
        run = HttpCareersRun(
            hosts=self._hosts,
            config=self._config,
            cache=self._cache,
            agent=self._agent,
            transport=self._transport,
            clock=self._clock,
            pause=self._pause,
            now=self._now,
        )
        started = self._clock()
        raised: BaseException | None = None
        try:
            yield run
        except BaseException as err:
            raised = err
            raise
        finally:
            run.close()
            self._audit(run_key, run, started, raised)

    def _audit(
        self, run_key: str, run: "HttpCareersRun", started: float, raised: BaseException | None
    ) -> None:
        tallies = run.tallies
        contacted = tuple(
            sorted(h[:MAX_PAYLOAD_TEXT] for h, t in tallies.items() if t.requests > 0)
        )
        extra = {} if raised is None else observability.describe_error(raised)
        observability.emit(
            RUN_EVENT,
            component=Component.CAREERS,
            level="info" if raised is None else "error",
            run_key=run_key,
            status=STATUS_OK if raised is None else STATUS_RAISED,
            duration_ms=max(0, round((self._clock() - started) * 1000)),
            payload={
                "hosts": contacted,
                "requests": sum(tally.requests for tally in tallies.values()),
                **extra,
            },
            detail={
                "hosts": {
                    host[:MAX_PAYLOAD_TEXT]: tally.as_detail()
                    for host, tally in sorted(tallies.items())
                },
                "robots": run.robots_states,
                "cache_write_errors": run.cache_write_errors,
            },
        )


class HttpCareersRun:
    """One run's reads; implements ``CareersRun``. Not thread-safe: one run, one caller."""

    def __init__(  # noqa: PLR0913 - the run's whole discipline, bound once
        self,
        *,
        hosts: frozenset[str],
        config: CareersConfig,
        cache: SitemapCache,
        agent: str,
        transport: httpx.BaseTransport | None,
        clock: Clock,
        pause: Pause,
        now: WallClock,
    ) -> None:
        """Bind the run; the fetcher builds it."""
        self._hosts = hosts
        self._config = config
        self._cache = cache
        self._agent = agent
        self._transport = transport
        self._clock = clock
        self._pause = pause
        self._now = now
        self._tallies: dict[str, HostTally] = {}
        self._robots: dict[str, RobotsPolicy] = {}
        self._last_sent: dict[str, float] = {}
        self._cache_write_errors = 0
        self._closed = False

    @property
    def tallies(self) -> Mapping[str, HostTally]:
        """Each host's requests and outcomes so far."""
        return dict(self._tallies)

    @property
    def robots_states(self) -> dict[str, str]:
        """What each contacted host's ``robots.txt`` came to."""
        return {host: policy.state.value for host, policy in sorted(self._robots.items())}

    @property
    def cache_write_errors(self) -> int:
        """Sitemaps read but not cached because the cache could not be written."""
        return self._cache_write_errors

    def close(self) -> None:
        """End the run; any later read raises."""
        self._closed = True

    def get(self, url: str) -> FetchResult:
        """Read ``url``; see ``CareersRun.get``."""
        self._require_open()
        host = self._permitted_host(url)
        if host is None:
            return self._finish(url, FetchResult(url, FetchStatus.HOST_REFUSED))
        return self._finish(url, self._fetch(url, {}).result)

    def get_sitemap(self, url: str) -> FetchResult:
        """Read the sitemap at ``url``, cached for ``sitemap_ttl_hours``; see the port."""
        self._require_open()
        if self._permitted_host(url) is None:
            return self._finish(url, FetchResult(url, FetchStatus.HOST_REFUSED))
        cached = self._cache.load(url)
        ttl = timedelta(hours=self._config.sitemap_ttl_hours)
        if cached is not None and cached.is_fresh(self._now(), ttl):
            return self._finish(url, self._from_cache(cached))
        headers = {} if cached is None else cached.conditional_headers()
        outcome = self._fetch(url, headers)
        response = outcome.response
        if cached is not None and response is not None and response.status == NOT_MODIFIED:
            refreshed = CachedSitemap(
                url,
                cached.body,
                validator_or_none(response.etag) or cached.etag,
                validator_or_none(response.last_modified) or cached.last_modified,
                self._now(),
            )
            self._store(refreshed)
            return self._finish(url, self._from_cache(refreshed, response))
        if outcome.result.ok and response is not None and response.body is not None:
            fresh = CachedSitemap(
                url,
                response.body,
                validator_or_none(response.etag),
                validator_or_none(response.last_modified),
                self._now(),
            )
            self._store(fresh)
        return self._finish(url, outcome.result)

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("this careers run has ended: open a new one")

    def _permitted_host(self, url: str) -> str | None:
        """The host of ``url`` when it may be read: ``https``, no credentials, permitted."""
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        host = (parts.hostname or "").rstrip(".")
        if parts.scheme != HTTPS or port not in (None, HTTPS_PORT):
            return None
        if parts.username is not None or parts.password is not None:
            return None
        if host not in self._hosts or job_board_of(host) is not None:
            return None
        return host

    def _finish(self, url: str, result: FetchResult) -> FetchResult:
        key = _host_key(url)
        tally = self._tallies.get(key, HostTally(key))
        self._tallies[key] = tally.with_outcome(result.status)
        return result

    def _from_cache(self, cached: CachedSitemap, response: _Response | None = None) -> FetchResult:
        return FetchResult(
            cached.url,
            FetchStatus.OK,
            body=cached.body,
            final_url=cached.url,
            http_status=None if response is None else response.status,
            from_cache=True,
        )

    def _store(self, entry: CachedSitemap) -> None:
        try:
            self._cache.store(entry)
        except OSError:  # the body was read: it is returned, and the audit counts the miss
            self._cache_write_errors += 1

    def _robots_for(self, host: str) -> RobotsPolicy | FetchStatus:
        """The host's policy, read on first contact; ``cap_reached`` when it cannot be read."""
        known = self._robots.get(host)
        if known is not None:
            return known
        outcome = self._exchange(f"https://{host}{ROBOTS_PATH}", {}, check_robots=False)
        if outcome.result.status is FetchStatus.CAP_REACHED:
            return FetchStatus.CAP_REACHED
        response = outcome.response
        usable = outcome.result.status in (FetchStatus.OK, FetchStatus.HTTP_ERROR)
        policy = (
            policy_for(response.status, response.body)
            if usable and response is not None
            else UNAVAILABLE
        )
        self._robots[host] = policy
        return policy

    def _robots_refusal(self, url: str, host: str) -> FetchStatus | None:
        policy = self._robots_for(host)
        if isinstance(policy, FetchStatus):
            return policy
        if not policy.available:
            return FetchStatus.ROBOTS_UNAVAILABLE
        if not policy.allows(url):
            return FetchStatus.ROBOTS_DISALLOWED
        return None

    def _fetch(self, url: str, headers: Mapping[str, str]) -> _Outcome:
        return self._exchange(url, headers, check_robots=True)

    def _exchange(self, url: str, headers: Mapping[str, str], *, check_robots: bool) -> _Outcome:
        """GET ``url``, following at most three permitted redirects by hand."""
        current = url
        for hop in range(MAX_REDIRECTS + 1):
            host = _host_key(current)
            if check_robots:
                refusal = self._robots_refusal(current, host)
                if refusal is FetchStatus.CAP_REACHED or (refusal is not None and hop == 0):
                    return _Outcome(FetchResult(url, refusal))
                if refusal is not None:
                    return _Outcome(FetchResult(url, FetchStatus.REDIRECT_REFUSED))
            if self._capped(host):
                return _Outcome(FetchResult(url, FetchStatus.CAP_REACHED))
            response = self._send(host, current, headers if hop == 0 else {})
            if isinstance(response, FetchStatus):
                return _Outcome(FetchResult(url, response, final_url=current))
            target = self._redirect_target(response)
            if target is None:
                return _Outcome(_result(url, response), response)
            off_robots = not check_robots and urlsplit(target).path != ROBOTS_PATH
            if hop == MAX_REDIRECTS or off_robots or self._permitted_host(target) is None:
                refused = FetchResult(
                    url,
                    FetchStatus.REDIRECT_REFUSED,
                    final_url=current,
                    http_status=response.status,
                )
                return _Outcome(refused, response)
            current = target
        raise AssertionError("unreachable: the last hop always returns")  # pragma: no cover

    @staticmethod
    def _redirect_target(response: _Response) -> str | None:
        if response.status not in REDIRECT_CODES or not response.location:
            return None
        return urljoin(response.url, response.location)

    def _capped(self, host: str) -> bool:
        tally = self._tallies.get(host)
        return tally is not None and tally.requests >= self._config.max_requests_per_host

    def _interval(self, host: str) -> float:
        policy = self._robots.get(host)
        delay = None if policy is None else policy.crawl_delay  # at most 60 s, or unavailable
        return max(self._config.min_interval_seconds, delay or 0.0)

    def _space(self, host: str) -> None:
        """Wait until ``host``'s last request is at least its interval behind."""
        last = self._last_sent.get(host)
        if last is not None:
            wait = last + self._interval(host) - self._clock()
            if wait > 0:
                self._pause(wait)
        self._last_sent[host] = self._clock()

    def _send(self, host: str, url: str, headers: Mapping[str, str]) -> _Response | FetchStatus:
        """One GET, spaced and counted; a fresh client, so no cookie survives it."""
        self._space(host)
        tally = self._tallies.get(host, HostTally(host))
        self._tallies[host] = tally.with_request()
        started = self._clock()
        try:
            with (
                httpx.Client(
                    transport=self._transport,
                    timeout=self._config.timeout_seconds,
                    follow_redirects=False,
                    trust_env=False,  # no proxy or .netrc from the environment
                    headers={"User-Agent": self._agent},
                ) as client,
                client.stream("GET", url, headers=dict(headers)) as response,
            ):
                return self._read(url, response, started)
        except SEND_ERRORS:
            return FetchStatus.NETWORK_ERROR

    def _read(self, url: str, response: httpx.Response, started: float) -> _Response | FetchStatus:
        """The response, its body read for a 2xx only, within ``max_body_bytes``.

        httpx's timeout bounds each read; a server trickling bytes is also cut off once the
        whole request has run ``timeout_seconds``, as a ``network_error``.
        """
        limit = self._config.max_body_bytes
        body: bytes | None = None
        if response.is_success:
            declared = response.headers.get("Content-Length", "")
            if declared.isdigit() and int(declared) > limit:
                return FetchStatus.TOO_LARGE
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                if self._clock() - started > self._config.timeout_seconds:
                    return FetchStatus.NETWORK_ERROR
                size += len(chunk)
                if size > limit:
                    return FetchStatus.TOO_LARGE
                chunks.append(chunk)
            body = b"".join(chunks)
        return _Response(
            url=url,
            status=response.status_code,
            body=body,
            content_type=response.headers.get("Content-Type"),
            location=response.headers.get("Location"),
            etag=response.headers.get("ETag"),
            last_modified=response.headers.get("Last-Modified"),
        )


def _host_key(url: str) -> str:
    """The host a read is counted under; ``-`` when ``url`` names none."""
    try:
        host = urlsplit(url).hostname
    except ValueError:  # an unclosed IPv6 bracket
        return UNKNOWN_HOST
    return (host or UNKNOWN_HOST).rstrip(".") or UNKNOWN_HOST


def _result(url: str, response: _Response) -> FetchResult:
    """``ok`` with the body for a 2xx, ``http_error`` with the code otherwise."""
    status = FetchStatus.OK if response.body is not None else FetchStatus.HTTP_ERROR
    return FetchResult(
        url,
        status,
        body=response.body,
        final_url=response.url,
        content_type=response.content_type,
        http_status=response.status,
    )


def as_careers_fetcher(fetcher: HttpCareersFetcher) -> CareersFetcher:
    """``fetcher`` as the port: mypy checks here that the adapter conforms to it."""
    return fetcher


def as_careers_run(run: HttpCareersRun) -> CareersRun:
    """``run`` as the port: mypy checks here that the adapter's run conforms to it."""
    return run
