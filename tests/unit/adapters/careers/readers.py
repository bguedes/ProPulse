"""Fakes for the readers' tests (story 8.3a): a scripted run and the hand-written fixtures."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from propulse.domain.careers import (
    ROBOTS_UNAVAILABLE,
    FetchResult,
    FetchStatus,
    HostTally,
    RobotsSitemaps,
)
from propulse.domain.employers import AtsKind, Employer

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "careers"

BCG_INDEX = "https://careers.bcg.com/global/en/sitemap_index.xml"
BCG_CHILD_1 = "https://careers.bcg.com/global/en/sitemap1.xml"
BCG_CHILD_2 = "https://careers.bcg.com/global/en/sitemap2.xml"
CAPGEMINI_SITEMAP = "https://careers.capgemini.com/sitemap.xml"
WORKDAY_HOST = "accenture.wd103.myworkdayjobs.com"
ACCENTURE_SITEMAP = f"https://{WORKDAY_HOST}/AccentureCareers/siteMap.xml"
LEADERSHIP_SITEMAP = f"https://{WORKDAY_HOST}/AccentureLeadershipCareers/siteMap.xml"

BCG = Employer(name="BCG", aliases=("BCG",), kind=AtsKind.PHENOM, sitemaps=(BCG_INDEX,))
CAPGEMINI = Employer(
    name="Capgemini",
    aliases=("Capgemini",),
    kind=AtsKind.SUCCESSFACTORS,
    sitemaps=(CAPGEMINI_SITEMAP,),
)
ACCENTURE = Employer(
    name="Accenture",
    aliases=("Accenture", "Accenture France"),
    kind=AtsKind.WORKDAY,
    host=WORKDAY_HOST,
    tenant="accenture",
    sites=("AccentureCareers", "AccentureLeadershipCareers"),
)
GREENHOUSE = Employer(name="Acme", aliases=("Acme",), kind=AtsKind.GREENHOUSE, board="acme")
LEVER = Employer(name="Acme", aliases=("Acme",), kind=AtsKind.LEVER, board="acme")
ASHBY = Employer(name="Acme", aliases=("Acme",), kind=AtsKind.ASHBY, board="acme")


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def ok(url: str, body: bytes) -> FetchResult:
    return FetchResult(url, FetchStatus.OK, body=body, final_url=url, http_status=200)


def failed(url: str, status: FetchStatus = FetchStatus.HTTP_ERROR) -> FetchResult:
    return FetchResult(url, status)


type SearchCall = tuple[str, str, str, str, int]
type SearchAnswer = Callable[[SearchCall], FetchResult]


@dataclass
class FakeRun:
    """A ``CareersRun`` answering from a script; an unscripted URL is a 404."""

    pages: dict[str, FetchResult | bytes] = field(default_factory=dict)
    search_answer: SearchAnswer | None = None
    reads: list[str] = field(default_factory=list)
    searches: list[SearchCall] = field(default_factory=list)
    accepts: list[str | None] = field(default_factory=list)
    sitemaps: dict[str, tuple[str, ...] | str | None] = field(default_factory=dict)
    """Each host's ``Sitemap:`` lines, as ``robots_sitemaps`` answers them (story 8.6b)."""
    robots_asked: list[str] = field(default_factory=list)

    def _answer(self, url: str) -> FetchResult:
        self.reads.append(url)
        page = self.pages.get(url)
        if page is None:
            return FetchResult(url, FetchStatus.HTTP_ERROR, http_status=404)
        return ok(url, page) if isinstance(page, bytes) else page

    @property
    def tallies(self) -> dict[str, HostTally]:
        """Each host's requests: one per read, as no ``robots.txt`` is scripted."""
        counts: dict[str, int] = {}
        for url in self.reads:
            host = url.split("/")[2]
            counts[host] = counts.get(host, 0) + 1
        return {host: HostTally(host, count) for host, count in counts.items()}

    def get(self, url: str, *, accept: str | None = None) -> FetchResult:
        self.accepts.append(accept)
        return self._answer(url)

    def get_sitemap(self, url: str) -> FetchResult:
        return self._answer(url)

    def robots_sitemaps(self, host: str) -> RobotsSitemaps:
        """The scripted ``Sitemap:`` lines of ``host``: a tuple, ``None`` (unavailable), or a
        cause string."""
        self.robots_asked.append(host)
        found = self.sitemaps.get(host)
        if found is None:
            return RobotsSitemaps(cause=ROBOTS_UNAVAILABLE)
        if isinstance(found, str):
            return RobotsSitemaps(cause=found)
        return RobotsSitemaps(found)

    def post_workday_search(
        self, host: str, tenant: str, site: str, text: str, offset: int
    ) -> FetchResult:
        call = (host, tenant, site, text, offset)
        self.searches.append(call)
        assert self.search_answer is not None, "no search scripted"
        return self.search_answer(call)
