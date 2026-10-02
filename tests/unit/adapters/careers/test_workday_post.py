"""Story 8.3a: the run's one POST, Workday's ``/wday/cxs`` search, bounded as ADR-0010 names it.

Through the real fetcher, a scripted mock transport and a fake clock. No network is used.
"""

import json
from pathlib import Path

import httpx
import pytest

from propulse.adapters.careers.fetcher import (
    RUN_EVENT,
    registry_workday_sites,
    workday_search_body,
    workday_search_url,
)
from propulse.domain.careers import FetchStatus
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.adapters.careers.readers import ACCENTURE, BCG, WORKDAY_HOST, fixture
from tests.unit.adapters.careers.support import RUN_KEY, FakeTime, Site, config, fetcher

SITE = "AccentureCareers"
SEARCH = f"https://{WORKDAY_HOST}/wday/cxs/accenture/{SITE}/jobs"
REGISTRY = EmployerRegistry(employers=(ACCENTURE, BCG))


def _search_site(site: Site) -> None:
    site.robots(WORKDAY_HOST)
    site.reply(SEARCH, 200, fixture("workday_search_page.json"))


def test_the_search_is_a_post_of_the_fixed_body_to_the_registry_path(
    site: Site, time: FakeTime, tmp_path: Path
) -> None:
    _search_site(site)

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        result = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI Architect", 20)

    assert result.status is FetchStatus.OK
    assert result.body == fixture("workday_search_page.json")
    assert result.final_url == SEARCH
    robots, post = site.requests
    assert (robots.method, str(robots.url)) == ("GET", f"https://{WORKDAY_HOST}/robots.txt")
    assert (post.method, str(post.url)) == ("POST", SEARCH)
    assert json.loads(post.content) == {
        "appliedFacets": {},
        "limit": 20,
        "offset": 20,
        "searchText": "AI Architect",
    }
    assert post.headers["Content-Type"] == "application/json"
    assert post.headers["User-Agent"].startswith("ProPulse/")
    assert "Cookie" not in post.headers
    assert "Authorization" not in post.headers
    assert site.sent_at[1] - site.sent_at[0] >= 1.0  # spaced like a GET


@pytest.mark.parametrize(
    ("host", "tenant", "site_name"),
    [
        (WORKDAY_HOST, "accenture", "AvanadeCareers"),  # a site the entry does not declare
        (WORKDAY_HOST, "other", SITE),  # another tenant
        ("evil.wd1.myworkdayjobs.com", "accenture", SITE),  # another host
        ("careers.bcg.com", "accenture", SITE),  # a permitted host, but not a Workday one
        (WORKDAY_HOST, "accenture", "../x"),
    ],
)
def test_an_undeclared_host_tenant_or_site_is_refused_and_nothing_is_sent(
    site: Site, tmp_path: Path, host: str, tenant: str, site_name: str
) -> None:
    _search_site(site)

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        result = run.post_workday_search(host, tenant, site_name, "AI", 0)

    assert result.status is FetchStatus.HOST_REFUSED
    assert site.requests == []


def test_the_host_is_compared_case_insensitively(site: Site, tmp_path: Path) -> None:
    _search_site(site)

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        result = run.post_workday_search(WORKDAY_HOST.upper() + ".", "accenture", SITE, "AI", 0)

    assert result.ok
    assert str(site.requests[-1].url) == SEARCH


@pytest.mark.parametrize(
    ("text", "offset"),
    [("AI", -20), ("AI", 7), ("AI", 100), ("AI", True), ("x" * 201, 0), ("AI\nArchitect", 0)],
)
def test_a_text_or_offset_out_of_bounds_raises_and_sends_nothing(
    site: Site, tmp_path: Path, text: str, offset: int
) -> None:
    _search_site(site)

    with (
        fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run,
        pytest.raises(ValueError, match="Workday search"),
    ):
        run.post_workday_search(WORKDAY_HOST, "accenture", SITE, text, offset)

    assert site.requests == []


def test_robots_disallowing_the_search_is_obeyed(site: Site, tmp_path: Path) -> None:
    site.robots(WORKDAY_HOST, b"User-agent: *\nDisallow: /wday/cxs/\n")
    site.reply(SEARCH, 200, b"{}")

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        result = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 0)

    assert result.status is FetchStatus.ROBOTS_DISALLOWED
    assert [request.method for request in site.requests] == ["GET"]


def test_the_search_counts_toward_the_cap(site: Site, tmp_path: Path) -> None:
    _search_site(site)
    settings = config(max_requests_per_host=2)

    with fetcher(site, tmp_path, registry=REGISTRY, settings=settings).run(RUN_KEY) as run:
        first = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 0)
        second = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 20)

    assert first.ok
    assert second.status is FetchStatus.CAP_REACHED
    assert len(site.requests) == 2


def test_a_redirect_answer_is_never_followed(site: Site, tmp_path: Path) -> None:
    site.robots(WORKDAY_HOST)
    site.reply(SEARCH, 307, b"", Location=f"https://{WORKDAY_HOST}/elsewhere")

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        result = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 0)

    assert result.status is FetchStatus.REDIRECT_REFUSED
    assert result.http_status == 307
    assert len(site.requests) == 2


def test_an_http_or_network_error_is_named(site: Site, tmp_path: Path) -> None:
    site.robots(WORKDAY_HOST)
    site.reply(SEARCH, 422, b'{"error": "bad"}')

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        error = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 0)

        def broken(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("reset", request=request)

        site.route(SEARCH, broken)
        network = run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 20)

    assert (error.status, error.http_status) == (FetchStatus.HTTP_ERROR, 422)
    assert network.status is FetchStatus.NETWORK_ERROR


def test_the_search_is_in_the_run_audit(site: Site, tmp_path: Path, sink: RecordingSink) -> None:
    _search_site(site)

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 0)
        run.post_workday_search(WORKDAY_HOST, "accenture", "Nope", "AI", 0)

    [entry] = sink.by_event(RUN_EVENT)
    assert entry.payload["hosts"] == (WORKDAY_HOST,)
    assert entry.detail is not None
    assert entry.detail["hosts"] == {
        WORKDAY_HOST: {"requests": 2, "outcomes": {"host_refused": 1, "ok": 1}},
    }


def test_the_url_body_and_registry_sites_are_built_here() -> None:
    assert workday_search_url(WORKDAY_HOST, "accenture", SITE) == SEARCH
    assert workday_search_url("h", "a/b", "c d") == "https://h/wday/cxs/a%2Fb/c%20d/jobs"
    assert json.loads(workday_search_body("", 80)) == {
        "appliedFacets": {},
        "limit": 20,
        "offset": 80,
        "searchText": "",
    }
    assert registry_workday_sites(REGISTRY) == frozenset(
        {
            (WORKDAY_HOST, "accenture", "AccentureCareers"),
            (WORKDAY_HOST, "accenture", "AccentureLeadershipCareers"),
        }
    )


def test_a_workday_host_on_a_job_board_is_refused_even_when_declared(
    site: Site, tmp_path: Path
) -> None:
    board = Employer(
        name="Board",
        aliases=("Board",),
        kind=AtsKind.WORKDAY,
        host="jobs.linkedin.com",
        tenant="t",
        sites=("s",),
    )
    registry = EmployerRegistry(employers=(board,))

    with fetcher(site, tmp_path, registry=registry).run(RUN_KEY) as run:
        result = run.post_workday_search("jobs.linkedin.com", "t", "s", "AI", 0)

    assert result.status is FetchStatus.HOST_REFUSED
    assert site.requests == []


def test_a_closed_run_refuses_the_search_and_sends_nothing(site: Site, tmp_path: Path) -> None:
    _search_site(site)

    with fetcher(site, tmp_path, registry=REGISTRY).run(RUN_KEY) as run:
        pass
    with pytest.raises(RuntimeError, match="has ended"):
        run.post_workday_search(WORKDAY_HOST, "accenture", SITE, "AI", 0)

    assert site.requests == []
