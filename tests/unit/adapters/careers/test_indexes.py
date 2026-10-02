"""Story 8.3a: an employer's index, whatever its kind, and the Workday search over its sites.

Dispatch through a scripted run, then one reading end to end through the real fetcher and a mock
transport. No network is used.
"""

from pathlib import Path

from propulse.adapters.careers import index_employer, search_workday
from propulse.adapters.careers.fetcher import as_careers_run
from propulse.domain.careers import (
    NO_POSTING_URLS,
    NOT_REGISTERED,
    SOURCE_EMPTY,
    FetchResult,
    FetchStatus,
    IndexStatus,
    PostingRef,
)
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from tests.unit.adapters.careers.readers import (
    ACCENTURE,
    ACCENTURE_SITEMAP,
    BCG,
    BCG_CHILD_1,
    BCG_CHILD_2,
    BCG_INDEX,
    CAPGEMINI,
    CAPGEMINI_SITEMAP,
    GREENHOUSE,
    LEADERSHIP_SITEMAP,
    WORKDAY_HOST,
    FakeRun,
    SearchCall,
    failed,
    fixture,
    ok,
)
from tests.unit.adapters.careers.support import RUN_KEY, Site, fetcher

GREENHOUSE_LIST = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"


def test_a_phenom_employer_reads_each_of_its_sitemaps() -> None:
    other = "https://careers.bcg.com/fr/fr/sitemap.xml"
    employer = Employer(
        name="BCG", aliases=("BCG",), kind=AtsKind.PHENOM, sitemaps=(BCG_INDEX, other)
    )
    run = FakeRun(
        pages={
            BCG_INDEX: fixture("phenom_index.xml"),
            BCG_CHILD_1: fixture("phenom_urlset_1.xml"),
            BCG_CHILD_2: fixture("phenom_urlset_2.xml"),
            other: fixture("empty_urlset.xml"),
        }
    )

    result = index_employer(run, employer)

    assert result.status is IndexStatus.OK
    assert len(result.postings) == 2
    assert run.reads == [BCG_INDEX, BCG_CHILD_1, BCG_CHILD_2, other]


def test_a_successfactors_employer_reads_its_sitemap() -> None:
    run = FakeRun(pages={CAPGEMINI_SITEMAP: fixture("successfactors_sitemap.xml")})

    result = index_employer(run, CAPGEMINI)

    assert result.employer == "Capgemini"
    assert result.postings[0].title == "Paris Architecte Data"


def test_a_workday_employer_reads_the_sitemap_of_each_site() -> None:
    run = FakeRun(
        pages={
            ACCENTURE_SITEMAP: fixture("workday_sitemap.xml"),
            LEADERSHIP_SITEMAP: fixture("empty_urlset.xml"),
        }
    )

    result = index_employer(run, ACCENTURE)

    assert run.reads == [ACCENTURE_SITEMAP, LEADERSHIP_SITEMAP]
    assert result.status is IndexStatus.OK
    assert result.postings[0] == PostingRef(
        "AI Architect",
        "Paris",
        f"https://{WORKDAY_HOST}/AccentureCareers/job/Paris/AI-Architect_R00333731",
    )


def test_one_unreachable_site_is_not_hidden_by_the_others_postings() -> None:
    run = FakeRun(
        pages={
            ACCENTURE_SITEMAP: fixture("workday_sitemap.xml"),
            LEADERSHIP_SITEMAP: failed(LEADERSHIP_SITEMAP, FetchStatus.ROBOTS_UNAVAILABLE),
        }
    )

    result = index_employer(run, ACCENTURE)

    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, "robots_unavailable")
    assert len(result.postings) == 2  # still there for resolution


def test_a_board_employer_reads_its_board() -> None:
    run = FakeRun(pages={GREENHOUSE_LIST: fixture("greenhouse_jobs.json")})

    result = index_employer(run, GREENHOUSE)

    assert result.status is IndexStatus.OK
    assert run.reads == [GREENHOUSE_LIST]


def test_an_employer_declaring_no_source_sends_nothing() -> None:
    run = FakeRun()
    bare = Employer(name="X", aliases=("X",), kind=AtsKind.PHENOM)
    hostless = Employer(name="Y", aliases=("Y",), kind=AtsKind.WORKDAY, sites=("S",))

    for employer in (bare, hostless):
        result = index_employer(run, employer)
        assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, NOT_REGISTERED)
    assert run.reads == []


def test_a_workday_search_asks_every_declared_site() -> None:
    def answer(call: SearchCall) -> FetchResult:
        body = fixture("workday_search_page.json") if call[2] == "AccentureCareers" else _none()
        return ok("https://x/", body)

    run = FakeRun(search_answer=answer)

    result = search_workday(run, ACCENTURE, "AI Architect")

    assert [call[2] for call in run.searches] == [
        "AccentureCareers",
        "AccentureLeadershipCareers",
    ]
    assert result.status is IndexStatus.OK
    assert [p.title for p in result.postings] == [
        "AI Architect",
        "Generative AI Solution Architect",
    ]


def _none() -> bytes:
    return b'{"total": 0, "jobPostings": []}'


def test_a_workday_search_finding_nothing_anywhere_is_a_quiet_empty() -> None:
    run = FakeRun(search_answer=lambda call: ok("https://x/", _none()))

    result = search_workday(run, ACCENTURE, "Quantum Chef")

    assert (result.status, result.cause) == (IndexStatus.EMPTY, SOURCE_EMPTY)


def test_a_workday_search_of_another_kind_sends_nothing() -> None:
    run = FakeRun()

    result = search_workday(run, BCG, "AI Architect")

    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, NOT_REGISTERED)
    assert run.searches == []


def test_an_index_end_to_end_through_the_real_fetcher(site: Site, tmp_path: Path) -> None:
    site.robots("careers.bcg.com")
    site.reply(BCG_INDEX, 200, fixture("phenom_index.xml"))
    site.reply(BCG_CHILD_1, 200, fixture("phenom_urlset_1.xml"))
    site.reply(BCG_CHILD_2, 200, fixture("no_postings_sitemap.xml"))
    registry = EmployerRegistry(employers=(BCG,))

    with fetcher(site, tmp_path, registry=registry).run(RUN_KEY) as run:
        result = index_employer(as_careers_run(run), BCG)

    assert result.status is IndexStatus.OK
    assert [p.title for p in result.postings] == ["BCG Platinion Senior AI Tech Architect"]
    assert {request.method for request in site.requests} == {"GET"}


def test_a_child_sitemap_on_an_undeclared_host_is_refused_by_the_fetcher(
    site: Site, tmp_path: Path
) -> None:
    site.robots("careers.bcg.com")
    site.reply(
        BCG_INDEX,
        200,
        b"<sitemapindex><sitemap><loc>https://evil.example/s.xml</loc></sitemap></sitemapindex>",
    )
    registry = EmployerRegistry(employers=(BCG,))

    with fetcher(site, tmp_path, registry=registry).run(RUN_KEY) as run:
        result = index_employer(as_careers_run(run), BCG)

    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, "host_refused")
    assert all(request.url.host == "careers.bcg.com" for request in site.requests)


def test_a_sitemap_without_postings_through_the_real_fetcher_is_degraded(
    site: Site, tmp_path: Path
) -> None:
    site.robots("careers.bcg.com")
    site.reply(BCG_INDEX, 200, fixture("no_postings_sitemap.xml"))
    registry = EmployerRegistry(employers=(BCG,))

    with fetcher(site, tmp_path, registry=registry).run(RUN_KEY) as run:
        result = index_employer(as_careers_run(run), BCG)

    assert (result.status, result.cause) == (IndexStatus.EMPTY, NO_POSTING_URLS)
    assert result.degraded
