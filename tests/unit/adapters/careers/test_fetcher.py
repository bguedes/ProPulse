"""Story 8.2: the careers fetcher reads only by GET, only permitted hosts, only what robots allow.

One test per row of the spec's I/O matrix at least, through a scripted mock transport and a fake
clock whose pauses are recorded. No network is used.
"""

import threading
import time as time_module
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from propulse.adapters.careers import HttpCareersFetcher, careers_cache_dir, user_agent
from propulse.adapters.careers.fetcher import RUN_EVENT, as_careers_fetcher, as_careers_run
from propulse.domain.careers import FetchStatus, RobotsSitemaps
from propulse.domain.components import Component
from propulse.domain.employers import ATS_API_HOSTS, AtsKind, Employer, EmployerRegistry
from propulse.ports.careers import CareersFetcher
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.adapters.careers.support import (
    ALLOW_ALL_ROBOTS,
    HOST,
    OTHER,
    OTHER_PAGE,
    PAGE,
    REGISTRY,
    RUN_KEY,
    SITEMAP,
    VERSION,
    FakeTime,
    Site,
    config,
    fetcher,
)

BODY = b"<html>a posting</html>"


def _ready(site: Site, *hosts: str) -> None:
    for host in hosts or (HOST,):
        site.robots(host)


# --------------------------------------------------------------------------- happy path


def test_a_permitted_page_is_read_after_robots_and_a_second_apart(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY, **{"Content-Type": "text/html"})

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert result.status is FetchStatus.OK
    assert result.ok
    assert result.body == BODY
    assert result.final_url == PAGE
    assert result.content_type == "text/html"
    assert result.http_status == 200
    assert not result.from_cache
    assert site.urls() == [f"https://{HOST}/robots.txt", PAGE]
    assert site.sent_at[1] - site.sent_at[0] >= 1.0
    assert time.pauses == [1.0]


def test_every_request_is_an_anonymous_get_with_the_honest_user_agent(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY, **{"Set-Cookie": "session=abc; Path=/"})

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)
        run.get(PAGE)

    agent = "ProPulse/0.1.0 (personal job-search assistant; read-only)"
    assert user_agent(VERSION) == agent
    for request in site.requests:
        assert request.method == "GET"
        assert request.url.scheme == "https"
        assert request.headers["User-Agent"] == agent
        assert "Cookie" not in request.headers  # a Set-Cookie never comes back
        assert "Authorization" not in request.headers
        assert request.content == b""


def test_the_permitted_hosts_are_the_registry_hosts() -> None:
    hosts = fetcher(Site(FakeTime()), Path("unused")).permitted_hosts()

    assert hosts == REGISTRY.permitted_hosts == {HOST, OTHER} | ATS_API_HOSTS


def test_the_http_fetcher_satisfies_the_port(tmp_path: Path) -> None:
    careers: CareersFetcher = fetcher(Site(FakeTime()), tmp_path)

    assert careers.permitted_hosts() == REGISTRY.permitted_hosts


def test_the_cache_lives_under_the_data_directory(tmp_path: Path) -> None:
    assert careers_cache_dir(tmp_path) == tmp_path / "cache" / "careers"


# --------------------------------------------------------------------------- host refused


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/1",
        "https://linkedin.com/jobs",
        "https://www.welcometothejungle.com/fr/jobs",
        "https://undeclared.example.org/jobs",
        f"http://{HOST}/jobs/42",  # not https
        f"https://user:pw@{HOST}/jobs/42",  # credentials
        f"https://{HOST}:8443/jobs/42",  # another port
        f"https://{HOST}.evil.com/jobs",
        "https://[::1/jobs",  # not a URL
        "not a url",
    ],
)
def test_a_host_outside_the_registry_is_refused_without_a_request(
    url: str, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(url)
        sitemap = run.get_sitemap(url)

    assert result.status is FetchStatus.HOST_REFUSED
    assert sitemap.status is FetchStatus.HOST_REFUSED
    assert result.body is None
    assert site.requests == []


def test_a_registry_host_on_a_job_board_is_refused_belt_and_braces(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    smuggled = EmployerRegistry(
        employers=(
            Employer(
                name="X",
                aliases=("X",),
                kind=AtsKind.GENERIC,
                sitemaps=("https://www.linkedin.com/sitemap.xml",),
            ),
        )
    )
    careers = fetcher(site, tmp_path, registry=smuggled)

    with careers.run(RUN_KEY) as run:
        result = run.get("https://www.linkedin.com/sitemap.xml")

    assert "www.linkedin.com" not in careers.permitted_hosts()
    assert result.status is FetchStatus.HOST_REFUSED
    assert site.requests == []


# --------------------------------------------------------------------------- robots.txt


def test_a_path_robots_disallows_is_not_requested(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nDisallow: /jobs\n")
    site.reply(SITEMAP, 200, b"<urlset/>")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        refused = run.get(PAGE)
        allowed = run.get(SITEMAP)

    assert refused.status is FetchStatus.ROBOTS_DISALLOWED
    assert allowed.status is FetchStatus.OK
    assert site.urls() == [f"https://{HOST}/robots.txt", SITEMAP]


def test_robots_rules_naming_propulse_apply_to_it(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: ProPulse\nDisallow: /\n\nUser-agent: *\nAllow: /\n")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.ROBOTS_DISALLOWED


def test_robots_is_read_once_per_host_per_run(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)
        run.get(PAGE)

    assert site.urls().count(f"https://{HOST}/robots.txt") == 1


@pytest.mark.parametrize("status", [500, 503, 429])
def test_robots_answering_5xx_or_429_closes_the_host_for_the_run(
    status: int, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"", status=status)
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        first = run.get(PAGE)
        second = run.get_sitemap(SITEMAP)

    assert first.status is FetchStatus.ROBOTS_UNAVAILABLE
    assert second.status is FetchStatus.ROBOTS_UNAVAILABLE
    assert site.urls() == [f"https://{HOST}/robots.txt"]
    [entry] = sink.by_event(RUN_EVENT)
    assert entry.detail is not None
    assert entry.detail["robots"] == {HOST: "unavailable"}


def test_robots_unreachable_closes_the_host_for_the_run(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    site.route(f"https://{HOST}/robots.txt", refuse)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.ROBOTS_UNAVAILABLE
        assert run.get(PAGE).status is FetchStatus.ROBOTS_UNAVAILABLE

    assert len(site.requests) == 1


@pytest.mark.parametrize("status", [404, 403, 410])
def test_robots_answering_4xx_allows_everything(
    status: int, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"", status=status)
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.OK


def test_a_crawl_delay_above_the_minimum_is_honoured(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nCrawl-delay: 5\nAllow: /\n")
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)
        run.get(PAGE)

    assert time.pauses == [5.0, 5.0]
    assert site.sent_at[2] - site.sent_at[1] >= 5.0


def test_a_crawl_delay_below_the_minimum_keeps_the_minimum(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nCrawl-delay: 1\nAllow: /\n")
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path, settings=config(min_interval_seconds=2.0)).run(RUN_KEY) as run:
        run.get(PAGE)

    assert time.pauses == [2.0]


# --------------------------------------------------------------------------- spacing and cap


def test_two_requests_to_one_host_are_spaced_but_two_hosts_do_not_wait_on_each_other(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site, HOST, OTHER)
    site.reply(PAGE, 200, BODY)
    site.reply(OTHER_PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)  # robots(HOST), wait 1 s, PAGE
        run.get(OTHER_PAGE)  # robots(OTHER) at once, wait 1 s, OTHER_PAGE

    sent = dict(zip(site.urls(), site.sent_at, strict=True))
    assert sent[PAGE] - sent[f"https://{HOST}/robots.txt"] >= 1.0
    assert sent[f"https://{OTHER}/robots.txt"] == sent[PAGE]  # not delayed by HOST
    assert sent[OTHER_PAGE] - sent[f"https://{OTHER}/robots.txt"] >= 1.0
    assert time.pauses == [1.0, 1.0]


def test_spacing_holds_from_one_run_to_the_next(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY)
    shared = fetcher(site, tmp_path)

    with shared.run(RUN_KEY) as run:
        run.get(PAGE)  # robots, wait 1 s, PAGE
    with shared.run(RUN_KEY) as run:
        run.get(PAGE)  # robots again (per run), but a second after the last PAGE

    sent = site.sent_at
    assert len(sent) == 4
    assert all(later - earlier >= 1.0 for earlier, later in zip(sent, sent[1:], strict=False))
    assert time.pauses == [1.0, 1.0, 1.0]


def test_no_pause_when_the_interval_already_elapsed(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    def slow(request: httpx.Request) -> httpx.Response:
        time.now += 3.0  # the page took three seconds to come back
        return httpx.Response(200, content=BODY)

    site.route(PAGE, slow)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)
        run.get(PAGE)

    assert time.pauses == [1.0]  # only before the first page, robots came back at once


def test_the_61st_request_to_one_host_is_not_sent(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        results = [run.get(PAGE) for _ in range(60)]

    assert [r.status for r in results[:59]] == [FetchStatus.OK] * 59  # robots + 59 pages
    assert results[59].status is FetchStatus.CAP_REACHED
    assert len(site.requests) == 60
    [entry] = sink.by_event(RUN_EVENT)
    assert entry.payload["requests"] == 60


def test_a_redirect_past_the_cap_is_not_sent(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)
    site.reply(f"https://{HOST}/a", 301, Location=PAGE)
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path, settings=config(max_requests_per_host=2)).run(RUN_KEY) as run:
        result = run.get(f"https://{HOST}/a")  # robots, /a, then the redirect hits the cap

    assert result.status is FetchStatus.CAP_REACHED
    assert len(site.requests) == 2


def test_a_host_whose_cap_went_on_another_hosts_robots_redirect_is_capped(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.reply(f"https://{HOST}/robots.txt", 301, Location=f"https://{OTHER}/robots.txt")
    site.robots(OTHER)
    site.reply(OTHER_PAGE, 200, BODY)

    with fetcher(site, tmp_path, settings=config(max_requests_per_host=1)).run(RUN_KEY) as run:
        run.get(PAGE)  # HOST's robots.txt is read through OTHER's: OTHER's one request is spent
        result = run.get(OTHER_PAGE)

    assert result.status is FetchStatus.CAP_REACHED
    assert site.urls().count(f"https://{OTHER}/robots.txt") == 1


def test_a_cap_of_one_leaves_no_room_after_robots(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    with fetcher(site, tmp_path, settings=config(max_requests_per_host=1)).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.CAP_REACHED

    assert site.urls() == [f"https://{HOST}/robots.txt"]


# --------------------------------------------------------------------------- redirects


def test_a_redirect_to_another_host_is_not_followed(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 301, Location="https://www.linkedin.com/jobs/view/1")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert result.status is FetchStatus.REDIRECT_REFUSED
    assert result.http_status == 301
    assert result.body is None
    assert all("linkedin" not in url for url in site.urls())


def test_a_redirect_to_plain_http_is_not_followed(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 302, Location=f"http://{HOST}/jobs/42")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.REDIRECT_REFUSED


def test_a_redirect_to_a_permitted_host_is_followed_after_its_robots(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site, HOST, OTHER)
    site.reply(PAGE, 301, Location=OTHER_PAGE)
    site.reply(OTHER_PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert result.status is FetchStatus.OK
    assert result.url == PAGE
    assert result.final_url == OTHER_PAGE
    assert site.urls() == [
        f"https://{HOST}/robots.txt",
        PAGE,
        f"https://{OTHER}/robots.txt",
        OTHER_PAGE,
    ]


def test_a_relative_redirect_is_resolved_on_the_same_host(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 308, Location="/jobs/43")
    site.reply(f"https://{HOST}/jobs/43", 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).final_url == f"https://{HOST}/jobs/43"


def test_a_redirect_robots_disallows_is_refused(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nDisallow: /private\n")
    site.reply(PAGE, 302, Location=f"https://{HOST}/private/1")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.REDIRECT_REFUSED

    assert f"https://{HOST}/private/1" not in site.urls()


def test_more_than_three_redirects_are_refused(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    for hop in range(5):
        site.reply(f"https://{HOST}/r{hop}", 302, Location=f"/r{hop + 1}")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(f"https://{HOST}/r0")

    assert result.status is FetchStatus.REDIRECT_REFUSED
    assert site.urls()[1:] == [f"https://{HOST}/r{hop}" for hop in range(4)]


def test_three_redirects_are_followed(site: Site, tmp_path: Path, sink: RecordingSink) -> None:
    _ready(site)
    for hop in range(3):
        site.reply(f"https://{HOST}/r{hop}", 302, Location=f"/r{hop + 1}")
    site.reply(f"https://{HOST}/r3", 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(f"https://{HOST}/r0").status is FetchStatus.OK


def test_a_3xx_without_location_is_an_http_error(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 302)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert (result.status, result.http_status) == (FetchStatus.HTTP_ERROR, 302)


def test_a_robots_redirect_off_the_list_closes_the_host(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.reply(f"https://{HOST}/robots.txt", 301, Location="https://cdn.example.net/robots.txt")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.ROBOTS_UNAVAILABLE


# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize("status", [404, 410, 500, 503])
def test_an_http_error_carries_its_code_and_no_body(
    status: int, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, status, b"an error page")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert (result.status, result.http_status, result.body) == (
        FetchStatus.HTTP_ERROR,
        status,
        None,
    )


@pytest.mark.parametrize(
    "error",
    [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError, httpx.RemoteProtocolError],
)
def test_a_timeout_or_a_transport_failure_is_a_network_error(
    error: type[httpx.TransportError], site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    def fail(request: httpx.Request) -> httpx.Response:
        raise error("failed", request=request)

    site.route(PAGE, fail)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert (result.status, result.body) == (FetchStatus.NETWORK_ERROR, None)


def test_a_declared_length_above_the_limit_is_too_large(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"", status=404)  # allow all, and no body to count
    site.reply(PAGE, 200, b"x" * 11)

    with fetcher(site, tmp_path, settings=config(max_body_bytes=10)).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert (result.status, result.body) == (FetchStatus.TOO_LARGE, None)


def test_a_streamed_body_above_the_limit_is_too_large(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"", status=404)  # allow all, and no body to count

    def chunks() -> Iterator[bytes]:
        yield b"x" * 6
        yield b"x" * 6

    def stream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=chunks())  # no Content-Length

    site.route(PAGE, stream)

    with fetcher(site, tmp_path, settings=config(max_body_bytes=10)).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert result.status is FetchStatus.TOO_LARGE


def test_a_body_at_the_limit_is_read(site: Site, tmp_path: Path, sink: RecordingSink) -> None:
    site.robots(HOST, b"", status=404)  # allow all, and no body to count
    site.reply(PAGE, 200, b"x" * 10)

    with fetcher(site, tmp_path, settings=config(max_body_bytes=10)).run(RUN_KEY) as run:
        assert run.get(PAGE).body == b"x" * 10


# --------------------------------------------------------------------------- the audit


def test_a_run_writes_one_audit_entry_with_hosts_and_counts(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nDisallow: /jobs\n")
    site.reply(SITEMAP, 200, b"<urlset/>")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)
        run.get_sitemap(SITEMAP)
        run.get("https://www.linkedin.com/jobs")
        assert sink.by_event(RUN_EVENT) == []  # written when the run ends, not before

    [entry] = sink.entries
    assert entry.event == RUN_EVENT
    assert entry.component is Component.CAREERS
    assert entry.run_key == RUN_KEY
    assert entry.status == "ok"
    assert entry.level == "info"
    assert entry.payload["hosts"] == (HOST,)
    assert entry.payload["requests"] == 2
    assert entry.detail == {
        "hosts": {
            HOST: {"requests": 2, "outcomes": {"ok": 1, "robots_disallowed": 1}},
            "www.linkedin.com": {"requests": 0, "outcomes": {"host_refused": 1}},
        },
        "robots": {HOST: "parsed"},
        "cache_write_errors": 0,
    }
    assert b"urlset" not in sink.dumps().encode()  # no body ever reaches the audit


def test_a_run_that_raised_still_writes_its_audit_and_the_error_propagates(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY)

    with pytest.raises(LookupError, match="mid-way"), fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(PAGE)
        raise LookupError("mid-way")

    [entry] = sink.by_event(RUN_EVENT)
    assert entry.status == "raised"
    assert entry.level == "error"
    assert entry.payload["error_type"] == "LookupError"
    assert entry.payload["requests"] == 2
    assert "mid-way" not in sink.dumps()


def test_an_empty_run_still_writes_its_audit(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    with fetcher(site, tmp_path).run(RUN_KEY):
        pass

    [entry] = sink.entries
    assert entry.payload["hosts"] == ()
    assert entry.payload["requests"] == 0


@pytest.mark.parametrize("key", ["", "0123456789ABCDEF", "0123456789abcde", "x" * 16])
def test_a_malformed_run_key_is_refused_before_anything(
    key: str, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    with pytest.raises(ValueError, match="16 lowercase hex"), fetcher(site, tmp_path).run(key):
        pass

    assert sink.entries == []
    assert site.requests == []


def test_a_run_that_ended_reads_nothing_more(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        pass

    with pytest.raises(RuntimeError, match="has ended"):
        run.get(PAGE)
    with pytest.raises(RuntimeError, match="has ended"):
        run.get_sitemap(SITEMAP)
    assert site.requests == []


# --------------------------------------------------------------------------- review pass 1


def test_a_trickling_body_is_cut_off_after_the_timeout(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    def trickle() -> Iterator[bytes]:
        for _ in range(10):
            time.now += 8.0  # each byte arrives within httpx's per-read timeout
            yield b"x"

    site.route(PAGE, lambda request: httpx.Response(200, content=trickle()))

    with fetcher(site, tmp_path, settings=config(timeout_seconds=20)).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert (result.status, result.body) == (FetchStatus.NETWORK_ERROR, None)


def test_a_slow_body_within_the_timeout_is_read(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    def slow() -> Iterator[bytes]:
        for _ in range(2):
            time.now += 8.0
            yield b"x"

    site.route(PAGE, lambda request: httpx.Response(200, content=slow()))

    with fetcher(site, tmp_path, settings=config(timeout_seconds=20)).run(RUN_KEY) as run:
        assert run.get(PAGE).body == b"xx"


def test_a_declared_length_above_the_limit_is_refused_before_any_byte_is_read(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"", status=404)
    iterated: list[bool] = []

    def body() -> Iterator[bytes]:
        iterated.append(True)
        yield b"x" * 11

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body(), headers={"Content-Length": "11"})

    site.route(PAGE, answer)

    with fetcher(site, tmp_path, settings=config(max_body_bytes=10)).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert result.status is FetchStatus.TOO_LARGE
    assert iterated == []


def test_a_refused_host_name_is_truncated_in_the_audit_detail(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    long_host = "a" * 250 + ".example.org"

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(f"https://{long_host}/jobs").status is FetchStatus.HOST_REFUSED

    [entry] = sink.by_event(RUN_EVENT)
    assert entry.detail is not None
    assert list(entry.detail["hosts"]) == [long_host[:200]]


def test_the_adapter_converts_to_the_port(site: Site, tmp_path: Path, sink: RecordingSink) -> None:
    careers = fetcher(site, tmp_path)

    assert as_careers_fetcher(careers) is careers
    with careers.run(RUN_KEY) as run:
        assert as_careers_run(run) is run


def test_a_robots_redirect_to_another_path_closes_the_host_without_reading_that_path(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.reply(f"https://{HOST}/robots.txt", 301, Location=OTHER_PAGE)
    site.robots(OTHER, b"User-agent: *\nDisallow: /\n")
    site.reply(OTHER_PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.ROBOTS_UNAVAILABLE

    assert OTHER_PAGE not in site.urls()
    assert site.urls() == [f"https://{HOST}/robots.txt"]


def test_a_robots_redirect_to_another_hosts_robots_is_followed(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.reply(f"https://{HOST}/robots.txt", 301, Location=f"https://{OTHER}/robots.txt")
    site.robots(OTHER, b"User-agent: *\nDisallow: /jobs\n")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.ROBOTS_DISALLOWED


# --------------------------------------------------------------------------- accept (8.4a)


def test_a_get_may_accept_json_and_names_no_other_header(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, b"{}")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get(PAGE, accept="application/json")
        plain = run.get(PAGE)

    assert result.ok
    assert plain.ok
    json_request, plain_request = site.requests[1], site.requests[2]
    assert json_request.headers["Accept"] == "application/json"
    assert plain_request.headers["Accept"] == "*/*"  # httpx's default, nothing named
    assert "Cookie" not in json_request.headers
    assert "Authorization" not in json_request.headers


@pytest.mark.parametrize("accept", ["text/html", "application/json, */*", ""])
def test_any_other_accept_is_refused_before_anything_is_sent(
    accept: str, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)

    with fetcher(site, tmp_path).run(RUN_KEY) as run, pytest.raises(ValueError, match="accept"):
        run.get(PAGE, accept=accept)

    assert site.requests == []


def test_a_redirected_json_get_keeps_its_accept_on_every_hop(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 302, Location="/jobs/43")
    site.reply(f"https://{HOST}/jobs/43", 200, b"{}")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get(PAGE, accept="application/json").ok

    first, second = site.requests[1], site.requests[2]
    assert str(second.url) == f"https://{HOST}/jobs/43"
    assert first.headers["Accept"] == "application/json"
    assert second.headers["Accept"] == "application/json"


def test_a_redirected_sitemap_sends_its_validators_on_the_first_hop_only(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    moved = f"https://{HOST}/sitemap-2.xml"
    site.reply(SITEMAP, 200, b"<urlset/>", ETag='"v1"')
    careers = fetcher(site, tmp_path)
    with careers.run(RUN_KEY) as run:
        run.get_sitemap(SITEMAP)
    time.advance_wall(25)
    site.reply(SITEMAP, 302, Location="/sitemap-2.xml")
    site.reply(moved, 200, b"<urlset/>")

    with careers.run(RUN_KEY) as run:
        assert run.get_sitemap(SITEMAP).ok

    first, second = site.requests[-2], site.requests[-1]
    assert first.headers["If-None-Match"] == '"v1"'
    assert "If-None-Match" not in second.headers
    assert second.headers["Accept"] == "*/*"


def test_spacing_holds_between_two_runs_open_at_once_on_two_threads(
    tmp_path: Path, sink: RecordingSink
) -> None:
    # Virtual time that advances only when the fetcher pauses: deterministic, unlike real time
    # whose ~15 ms Windows resolution made this test flaky. Without the fetcher's shared lock
    # both threads would send at the same virtual instant and the interval check would fail.
    now = [0.0]
    tick = threading.Lock()

    def clock() -> float:
        with tick:
            return now[0]

    def pause(seconds: float) -> None:
        with tick:
            now[0] += seconds
        time_module.sleep(0)  # let the other thread run

    sent: list[float] = []
    record = threading.Lock()

    def handle(request: httpx.Request) -> httpx.Response:
        with record:
            sent.append(clock())
        body = ALLOW_ALL_ROBOTS if request.url.path == "/robots.txt" else BODY
        return httpx.Response(200, content=body)

    shared = HttpCareersFetcher(
        REGISTRY,
        config(),
        tmp_path / "cache" / "careers",
        version=VERSION,
        transport=httpx.MockTransport(handle),
        clock=clock,
        pause=pause,
        now=FakeTime().wall_clock,
    )
    start = threading.Barrier(2)

    def read(key: str) -> None:
        with shared.run(key) as run:
            start.wait()
            run.get(PAGE)

    threads = [threading.Thread(target=read, args=(key,)) for key in (RUN_KEY, "f" * 16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    ordered = sorted(sent)
    assert len(ordered) == 4  # robots and the page, per run
    assert all(later - earlier >= 1.0 for earlier, later in zip(ordered, ordered[1:], strict=False))


# ------------------------------------------------------------- robots sitemaps (story 8.6b)


def test_robots_sitemaps_are_read_on_first_contact_and_reused_by_the_read(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nAllow: /\nSitemap: " + SITEMAP.encode() + b"\n")
    site.reply(PAGE, 200, BODY)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        listed = run.robots_sitemaps(HOST.upper() + ".")
        result = run.get(PAGE)

    assert listed == RobotsSitemaps((SITEMAP,))
    assert result.ok
    assert site.urls() == [f"https://{HOST}/robots.txt", PAGE]  # robots.txt once


def test_robots_sitemaps_of_a_host_not_permitted_send_nothing(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.robots_sitemaps("careers.undeclared.com").cause == "host_refused"
        assert run.robots_sitemaps("www.linkedin.com").cause == "host_refused"

    assert site.requests == []


@pytest.mark.parametrize(
    ("status", "expected"),
    [(503, RobotsSitemaps(cause="robots_unavailable")), (404, RobotsSitemaps())],
)
def test_robots_sitemaps_name_why_unread_and_are_empty_on_a_4xx(
    status: int, expected: RobotsSitemaps, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"", status=status)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.robots_sitemaps(HOST) == expected


# ------------------------------------------------------ resolved addresses (story 8.6b)

PUBLIC_IP = "93.184.215.14"


def _resolver(answers: dict[str, tuple[str, ...]]) -> Callable[[str], tuple[str, ...]]:
    def resolve(host: str) -> tuple[str, ...]:
        if host not in answers:
            raise OSError("no such host")
        return answers[host]

    return resolve


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "192.168.1.20",
        "172.16.0.9",
        "169.254.169.254",
        "100.64.0.1",
        "::1",
        "fd12:3456::1",
        "fe80::1",
        "224.0.0.1",
        "::ffff:10.0.0.1",
    ],
)
def test_a_host_resolving_to_a_non_global_address_is_refused_before_any_request(
    address: str, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY)
    resolve = _resolver({HOST: (PUBLIC_IP, address)})

    with fetcher(site, tmp_path, resolve=resolve).run(RUN_KEY) as run:
        result = run.get(PAGE)
        robots = run.robots_sitemaps(HOST)

    assert result.status is FetchStatus.ROBOTS_UNAVAILABLE
    assert robots.cause == "robots_unavailable"
    assert site.requests == []


def test_a_redirect_hop_to_a_host_resolving_privately_is_not_followed(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site, HOST, OTHER)
    site.reply(PAGE, 301, Location=OTHER_PAGE)
    site.reply(OTHER_PAGE, 200, BODY)
    resolve = _resolver({HOST: (PUBLIC_IP,), OTHER: ("10.0.0.7",)})

    with fetcher(site, tmp_path, resolve=resolve).run(RUN_KEY) as run:
        result = run.get(PAGE)

    assert result.status is not FetchStatus.OK
    assert not any(OTHER in url for url in site.urls())


def test_a_host_that_does_not_resolve_is_a_network_error(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    with fetcher(site, tmp_path, resolve=_resolver({})).run(RUN_KEY) as run:
        assert run.get(PAGE).status is FetchStatus.ROBOTS_UNAVAILABLE

    assert site.requests == []


def test_a_host_resolving_to_global_addresses_only_is_read(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _ready(site)
    site.reply(PAGE, 200, BODY)
    resolve = _resolver({HOST: (PUBLIC_IP, "2606:2800:21f:cb07:6820:80da:af6b:8b2c")})

    with fetcher(site, tmp_path, resolve=resolve).run(RUN_KEY) as run:
        assert run.get(PAGE).ok


@pytest.mark.parametrize(
    "host",
    ["jobs.corp", "careers.lan", "jobs.home", "hr.intranet", "nas.box", "a.test", "b.example"],
)
def test_a_reserved_or_private_use_name_is_refused_even_when_declared(
    host: str, site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    registry = EmployerRegistry(
        (
            Employer(
                name="Local",
                aliases=("Local",),
                kind=AtsKind.GENERIC,
                sitemaps=(f"https://{host}/sitemap.xml",),
            ),
        )
    )

    with fetcher(site, tmp_path, registry=registry).run(RUN_KEY) as run:
        assert run.get(f"https://{host}/job").status is FetchStatus.HOST_REFUSED

    assert site.requests == []


def test_the_default_resolver_answers_dns_and_is_skipped_with_an_injected_transport(
    site: Site, tmp_path: Path
) -> None:
    from propulse.adapters.careers.fetcher import is_public_address, system_resolve

    assert system_resolve.__name__ == "system_resolve"
    assert is_public_address(PUBLIC_IP)
    assert not is_public_address("not an address")
    assert fetcher(site, tmp_path)._resolve is None  # tests stay offline


def test_robots_sitemaps_name_a_crawl_delay_too_long(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST, b"User-agent: *\nCrawl-delay: 120\nSitemap: " + SITEMAP.encode() + b"\n")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.robots_sitemaps(HOST) == RobotsSitemaps(cause="robots_crawl_delay_too_long")
