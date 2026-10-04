"""Story 8.5's acceptance: when an employer's careers site changes, ``GET /api/watcher`` says so.

The real resolution worker resolves a Tailspin Systems offer through a scripted run that
answers the captured Tailspin Systems sitemap (anonymised, story 7.4), changed so that no URL
reads as a posting; the real careers health store records it, and the Watcher state the app
answers lists Tailspin Systems ``degraded`` ``no_posting_urls``. A later offer resolved on the
captured sitemap as it was clears it.
"""

from collections.abc import Callable
from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.adapters.careers.sitemaps import parse_sitemap
from propulse.adapters.store import (
    StoreCareersHealth,
    StoreOffers,
    StorePostingReads,
    StoreResolutions,
    StoreSessions,
    StoreWatcherRuns,
    run_migrations,
)
from propulse.api.app import create_app
from propulse.api.watcher import WATCHER_PATH
from propulse.domain.careers import FetchResult
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.resolution import ResolutionStatus
from propulse.domain.watcher import MailboxFetch
from propulse.pipeline.resolution import ResolutionWorker, ResolveStage
from propulse.pipeline.stages.discover import DiscoverStage
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import FakeFetcher
from tests.unit.adapters.careers.captured import (
    EMPTY_URLSET,
    body,
    changed_sitemap,
    url,
)
from tests.unit.adapters.careers.readers import FakeRun
from tests.unit.api.support import report_green

THRESHOLD = 70
INDEX, CHILD = "tailspin_sitemap.xml", "tailspin_child.xml"
TAILSPIN = Employer(
    name="Tailspin Systems",
    aliases=("Tailspin Systems",),
    kind=AtsKind.PHENOM,
    sitemaps=(url(INDEX),),
)
REGISTRY = EmployerRegistry((TAILSPIN,))


def _tailspin(child: bytes) -> FakeRun:
    """The captured Tailspin index; its captured child answers ``child``, the others nothing."""
    parsed = parse_sitemap(body(INDEX))
    assert isinstance(parsed, tuple)
    pages: dict[str, FetchResult | bytes] = dict.fromkeys(parsed[1], EMPTY_URLSET)
    return FakeRun(pages={**pages, url(INDEX): body(INDEX), url(CHILD): child})


def _offer(offers: StoreOffers, native_id: str, title: str) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=native_id,
        title=title,
        company="Tailspin Systems",
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}",
        snippet="snippet",
    )
    return offers.add(raw, hydration="snippet_only", description=None).offer


def _resolve(sessions: StoreSessions, script: FakeRun, offer: Offer) -> None:
    stage = ResolveStage(
        REGISTRY,
        FakeFetcher(script),
        StoreResolutions(sessions),
        index=index_employer,
        search=search_workday,
        postings=StorePostingReads(sessions),
        read=read_posting,
        health=StoreCareersHealth(sessions),
    )
    worker = ResolutionWorker(stage.run, REGISTRY, threshold=THRESHOLD)
    assert worker._put(offer)  # noqa: SLF001 - the Scorer's hand-over, without a Score
    assert worker.run_pending() == 1


class _NoMailbox:
    """No run is asked for here: only the state is read."""

    def is_configured(self) -> bool:
        return True

    def fetch(self, since: date) -> MailboxFetch:
        raise AssertionError("only the Watcher state is read")


def _watcher(sessions: StoreSessions) -> TestClient:
    stage = DiscoverStage(
        _NoMailbox(),
        lambda raw: None,
        MemoryOffers(),
        StoreWatcherRuns(sessions),
        first_run_days=14,
        careers_degraded=StoreCareersHealth(sessions).degraded_now,
    )
    app = create_app(lambda: report_green(True), watcher=stage, ttl=0)
    return TestClient(app, base_url="http://localhost")


def test_a_changed_tailspin_sitemap_is_listed_until_a_good_read_clears_it(
    make_engine: Callable[..., Engine],
) -> None:
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    offers, resolutions = StoreOffers(sessions), StoreResolutions(sessions)
    client = _watcher(sessions)
    broken = _offer(offers, "4242", "Delivery Lead")

    _resolve(sessions, _tailspin(changed_sitemap(CHILD)), broken)

    attempt = resolutions.latest_for_offer(broken.id)
    assert attempt is not None
    assert attempt.status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE
    [listed] = client.get(WATCHER_PATH).json()["data"]["careers_degraded"]
    assert (listed["employer"], listed["source"], listed["cause"]) == (
        "Tailspin Systems",
        "sitemap",
        "no_posting_urls",
    )

    healthy = _offer(offers, "4343", "Delivery Lead H/F")
    _resolve(sessions, _tailspin(body(CHILD)), healthy)

    assert client.get(WATCHER_PATH).json()["data"]["careers_degraded"] == []
    again = resolutions.latest_for_offer(healthy.id)
    assert again is not None
    assert again.status is ResolutionStatus.CANDIDATES_FOUND
