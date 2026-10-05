"""Fakes for the careers fetcher's tests: a scripted site, a fake clock, a small registry."""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from propulse.adapters.careers import HttpCareersFetcher
from propulse.config.careers import CareersConfig
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry

HOST = "careers.example.com"
OTHER = "jobs.other.com"
SITEMAP = f"https://{HOST}/sitemap.xml"
PAGE = f"https://{HOST}/jobs/42"
OTHER_PAGE = f"https://{OTHER}/jobs/7"
RUN_KEY = "0123456789abcdef"
VERSION = "0.1.0"
ALLOW_ALL_ROBOTS = b"User-agent: *\nAllow: /\n"
START = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)

REGISTRY = EmployerRegistry(
    employers=(
        Employer(name="Example", aliases=("Example",), kind=AtsKind.GENERIC, sitemaps=(SITEMAP,)),
        Employer(
            name="Other",
            aliases=("Other",),
            kind=AtsKind.GENERIC,
            sitemaps=(f"https://{OTHER}/sitemap.xml",),
        ),
    )
)


def config(**overrides: object) -> CareersConfig:
    """The shipped settings, with ``overrides``."""
    values: dict[str, object] = {
        "max_requests_per_host": 60,
        "min_interval_seconds": 1.0,
        "timeout_seconds": 20,
        "max_body_bytes": 20_000_000,
        "sitemap_ttl_hours": 24,
        **overrides,
    }
    return CareersConfig.model_validate(values)


class FakeTime:
    """A monotonic clock that a pause advances, recording each pause; and a wall clock."""

    def __init__(self) -> None:
        self.now = 100.0
        self.pauses: list[float] = []
        self.wall = START

    def clock(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds

    def wall_clock(self) -> datetime:
        return self.wall

    def advance_wall(self, hours: float) -> None:
        self.wall = self.wall + timedelta(hours=hours)


type Handler = Callable[[httpx.Request], httpx.Response]


class Site:
    """Answers by URL; records every request and the monotonic time it was sent at."""

    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.routes: dict[str, Handler] = {}
        self.requests: list[httpx.Request] = []
        self.sent_at: list[float] = []

    def route(self, url: str, handler: Handler) -> None:
        self.routes[url] = handler

    def reply(self, url: str, status: int = 200, body: bytes = b"", **headers: str) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(status, content=body, headers=headers)

        self.routes[url] = handler

    def robots(self, host: str, body: bytes = ALLOW_ALL_ROBOTS, status: int = 200) -> None:
        self.reply(f"https://{host}/robots.txt", status, body)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.sent_at.append(self.time.now)
        handler = self.routes.get(str(request.url))
        if handler is None:
            return httpx.Response(404)
        return handler(request)

    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)


def fetcher(
    site: Site,
    tmp_path: Path,
    *,
    registry: EmployerRegistry = REGISTRY,
    settings: CareersConfig | None = None,
    resolve: Callable[[str], Iterable[str]] | None = None,
) -> HttpCareersFetcher:
    return HttpCareersFetcher(
        registry,
        settings or config(),
        tmp_path / "cache" / "careers",
        version=VERSION,
        transport=site.transport,
        clock=site.time.clock,
        pause=site.time.pause,
        now=site.time.wall_clock,
        resolve=resolve,
    )
