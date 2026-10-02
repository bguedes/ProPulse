"""Story 8.2: sitemaps are served from a one-day cache and revalidated conditionally."""

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from propulse.adapters.careers.cache import CachedSitemap, SitemapCache
from propulse.adapters.careers.fetcher import RUN_EVENT
from propulse.domain.careers import FetchStatus
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.adapters.careers.support import (
    HOST,
    RUN_KEY,
    SITEMAP,
    START,
    FakeTime,
    Site,
    fetcher,
)

V1 = b"<urlset>v1</urlset>"
V2 = b"<urlset>v2</urlset>"
ROBOTS = f"https://{HOST}/robots.txt"


def _cache(tmp_path: Path) -> SitemapCache:
    return SitemapCache(tmp_path / "cache" / "careers")


def _entry(**overrides: object) -> CachedSitemap:
    values: dict[str, object] = {
        "url": SITEMAP,
        "body": V1,
        "etag": '"v1"',
        "last_modified": "Thu, 01 Oct 2026 06:00:00 GMT",
        "fetched_at": START,
        **overrides,
    }
    return CachedSitemap(**values)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- the files


def test_an_entry_round_trips_through_its_two_files(tmp_path: Path) -> None:
    cache = _cache(tmp_path)

    cache.store(_entry())

    assert cache.load(SITEMAP) == _entry()
    files = sorted(path.suffix for path in cache.directory.iterdir())
    assert files == [".body", ".json"]
    [meta] = cache.directory.glob("*.json")
    assert json.loads(meta.read_text(encoding="utf-8"))["etag"] == '"v1"'


def test_an_absent_entry_is_a_miss(tmp_path: Path) -> None:
    assert _cache(tmp_path).load(SITEMAP) is None


@pytest.mark.parametrize(
    "meta",
    [
        "not json",
        "[]",
        json.dumps({"url": "https://elsewhere.example/sitemap.xml", "fetched_at": "x"}),
        json.dumps({"url": SITEMAP, "fetched_at": "yesterday"}),
        json.dumps({"url": SITEMAP, "fetched_at": "2026-10-02T06:00:00"}),  # naive
    ],
)
def test_a_malformed_sidecar_is_a_miss(meta: str, tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    cache.store(_entry())
    [path] = cache.directory.glob("*.json")
    path.write_text(meta, encoding="utf-8")

    assert cache.load(SITEMAP) is None


def test_a_missing_body_is_a_miss(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    cache.store(_entry())
    [body] = cache.directory.glob("*.body")
    body.unlink()

    assert cache.load(SITEMAP) is None


def test_empty_validators_are_read_as_none(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    cache.store(_entry(etag=None, last_modified=None))

    entry = cache.load(SITEMAP)

    assert entry is not None
    assert entry.conditional_headers() == {}


def test_freshness_is_strictly_within_the_ttl_and_never_in_the_future() -> None:
    entry = _entry()
    day = timedelta(hours=24)

    assert entry.is_fresh(START, day)
    assert entry.is_fresh(START + timedelta(hours=23, minutes=59), day)
    assert not entry.is_fresh(START + day, day)
    assert not entry.is_fresh(START - timedelta(minutes=1), day)


def test_the_conditional_headers_carry_both_validators() -> None:
    assert _entry().conditional_headers() == {
        "If-None-Match": '"v1"',
        "If-Modified-Since": "Thu, 01 Oct 2026 06:00:00 GMT",
    }


# --------------------------------------------------------------------------- through a run


def test_a_sitemap_read_once_is_cached_with_its_validators(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)
    site.reply(SITEMAP, 200, V1, ETag='"v1"', **{"Last-Modified": "Thu, 01 Oct 2026 06:00:00 GMT"})

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.body, result.from_cache) == (FetchStatus.OK, V1, False)
    assert _cache(tmp_path).load(SITEMAP) == _entry()
    assert "If-None-Match" not in site.requests[-1].headers


def test_a_fresh_sitemap_is_served_from_the_cache_without_a_request(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(23)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.body, result.from_cache) == (FetchStatus.OK, V1, True)
    assert site.requests == []
    [entry] = sink.by_event(RUN_EVENT)
    assert entry.payload["requests"] == 0


def test_a_stale_sitemap_answered_304_is_served_from_the_cache_and_refreshed(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(25)
    site.robots(HOST)
    site.reply(SITEMAP, 304)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.body, result.from_cache) == (FetchStatus.OK, V1, True)
    assert result.http_status == 304
    conditional = site.requests[-1]
    assert conditional.method == "GET"
    assert conditional.headers["If-None-Match"] == '"v1"'
    assert conditional.headers["If-Modified-Since"] == "Thu, 01 Oct 2026 06:00:00 GMT"
    refreshed = _cache(tmp_path).load(SITEMAP)
    assert refreshed is not None
    assert refreshed.fetched_at == time.wall
    assert refreshed.body == V1


def test_a_stale_sitemap_answered_200_is_replaced(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(25)
    site.robots(HOST)
    site.reply(SITEMAP, 200, V2, ETag='"v2"')

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.body, result.from_cache) == (FetchStatus.OK, V2, False)
    replaced = _cache(tmp_path).load(SITEMAP)
    assert replaced is not None
    assert (replaced.body, replaced.etag, replaced.fetched_at) == (V2, '"v2"', time.wall)


def test_a_stale_sitemap_that_now_fails_returns_no_body_and_keeps_the_entry(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(25)
    site.robots(HOST)
    site.reply(SITEMAP, 500)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.http_status, result.body) == (FetchStatus.HTTP_ERROR, 500, None)
    assert _cache(tmp_path).load(SITEMAP) == _entry()


def test_a_304_without_a_cached_entry_is_an_http_error(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)
    site.reply(SITEMAP, 304)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.http_status) == (FetchStatus.HTTP_ERROR, 304)


def test_a_stale_sitemap_robots_now_disallows_is_not_requested(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(25)
    site.robots(HOST, b"User-agent: *\nDisallow: /\n")

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert result.status is FetchStatus.ROBOTS_DISALLOWED
    assert site.urls() == [ROBOTS]


def test_a_cache_that_cannot_be_written_still_returns_the_body_and_is_counted(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    (tmp_path / "cache").write_text("a file where the folder should be", encoding="utf-8")
    site.robots(HOST)
    site.reply(SITEMAP, 200, V1)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.body) == (FetchStatus.OK, V1)
    [entry] = sink.by_event(RUN_EVENT)
    assert entry.detail is not None
    assert entry.detail["cache_write_errors"] == 1


def test_a_page_read_by_get_is_never_cached(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)
    site.reply(SITEMAP, 200, V1)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        run.get(SITEMAP)

    assert not (tmp_path / "cache").exists()


def test_a_redirected_sitemap_is_cached_under_the_url_asked_for(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)
    moved = f"https://{HOST}/sitemaps/main.xml"
    site.reply(SITEMAP, 301, Location=moved)
    site.reply(moved, 200, V1)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        result = run.get_sitemap(SITEMAP)

    assert result.final_url == moved
    cached = _cache(tmp_path).load(SITEMAP)
    assert cached is not None
    assert cached.body == V1


def test_a_network_error_on_a_sitemap_is_named(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    site.route(SITEMAP, fail)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get_sitemap(SITEMAP).status is FetchStatus.NETWORK_ERROR


# --------------------------------------------------------------------------- review pass 1


def test_a_non_ascii_validator_is_dropped_and_the_revalidation_still_runs(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    site.robots(HOST)

    def answer(request: httpx.Request) -> httpx.Response:
        headers = [(b"ETag", '"vé"'.encode()), (b"Last-Modified", b"Thu, 01 Oct 2026 06:00:00 GMT")]
        return httpx.Response(200, content=V1, headers=headers)

    site.route(SITEMAP, answer)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get_sitemap(SITEMAP).status is FetchStatus.OK
    cached = _cache(tmp_path).load(SITEMAP)
    assert cached is not None
    assert (cached.etag, cached.last_modified) == (None, "Thu, 01 Oct 2026 06:00:00 GMT")

    time.advance_wall(25)
    site.reply(SITEMAP, 304)
    with fetcher(site, tmp_path).run("fedcba9876543210") as run:
        result = run.get_sitemap(SITEMAP)

    assert (result.status, result.from_cache) == (FetchStatus.OK, True)
    assert "If-None-Match" not in site.requests[-1].headers


def test_a_non_ascii_validator_in_a_sidecar_is_dropped_on_load(tmp_path: Path) -> None:
    cache = _cache(tmp_path)
    cache.store(_entry(etag='"vé"', last_modified="lundi"))

    loaded = cache.load(SITEMAP)

    assert loaded is not None
    assert (loaded.etag, loaded.last_modified) == (None, "lundi")


def test_conditional_headers_go_only_to_the_url_asked_for_not_a_redirect_target(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(25)
    site.robots(HOST)
    moved = f"https://{HOST}/sitemaps/main.xml"
    site.reply(SITEMAP, 301, Location=moved)
    site.reply(moved, 200, V2)

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get_sitemap(SITEMAP).body == V2

    first, second = site.requests[1], site.requests[2]
    assert first.headers["If-None-Match"] == '"v1"'
    assert "If-None-Match" not in second.headers
    assert "If-Modified-Since" not in second.headers


def test_a_host_served_only_from_the_cache_is_not_listed_as_contacted(
    site: Site, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get_sitemap(SITEMAP).from_cache

    [entry] = sink.by_event(RUN_EVENT)
    assert entry.payload["hosts"] == ()
    assert entry.detail is not None
    assert entry.detail["hosts"] == {HOST: {"requests": 0, "outcomes": {"ok": 1}}}


def test_a_304_with_new_validators_stores_them(
    site: Site, time: FakeTime, tmp_path: Path, sink: RecordingSink
) -> None:
    _cache(tmp_path).store(_entry())
    time.advance_wall(25)
    site.robots(HOST)
    site.reply(SITEMAP, 304, ETag='"v1b"')

    with fetcher(site, tmp_path).run(RUN_KEY) as run:
        assert run.get_sitemap(SITEMAP).from_cache

    refreshed = _cache(tmp_path).load(SITEMAP)
    assert refreshed is not None
    assert (refreshed.etag, refreshed.last_modified) == ('"v1b"', "Thu, 01 Oct 2026 06:00:00 GMT")
    assert refreshed.body == V1
