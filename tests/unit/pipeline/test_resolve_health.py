"""Story 8.5: each read of a resolution records its source's health; Workday's search falls back.

On a scripted careers run: the I/O matrix of the spec, from a changed sitemap to a recovery.
"""

import json
from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.domain.careers import (
    NO_PARSED_POSTINGS,
    NO_POSTING_URLS,
    POSTING_UNPARSEABLE,
    WRONG_SHAPE,
    FetchResult,
    FetchStatus,
    HealthSource,
    HealthStatus,
)
from propulse.domain.employers import EmployerRegistry
from propulse.domain.offers import Offer
from propulse.domain.postings import POSTING_NOT_LISTED, PostingRead, ReadStatus
from propulse.domain.resolution import ResolutionStatus
from propulse.pipeline.resolution import (
    DEGRADED_EVENT,
    HEALTH_FAILED_EVENT,
    RECOVERED_EVENT,
    ResolveStage,
)
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.resolution import (
    REGISTRY,
    THALES,
    THALES_PAGE,
    THALES_POSTING,
    THALES_SITEMAP,
    FakeFetcher,
    MemoryCareersHealth,
    MemoryPostingReads,
    MemoryResolutions,
    thales_run,
    urlset,
)
from tests.unit.adapters.careers.readers import (
    ACCENTURE,
    ACCENTURE_SITEMAP,
    GREENHOUSE,
    LEADERSHIP_SITEMAP,
    WORKDAY_HOST,
    FakeRun,
    SearchCall,
    failed,
    fixture,
    ok,
)

GREENHOUSE_LIST = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
SITEMAP_POSTING = f"https://{WORKDAY_HOST}/AccentureCareers/job/Paris/Architecte-IA_R1"
CXS_POSTING = f"https://{WORKDAY_HOST}/AccentureCareers/job/Paris/AI-Architect_R9"
type Row = tuple[str, HealthSource, str, str | None]


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _offer(company: str = "Thales", title: str = "Architecte IA H/F", n: int = 1) -> Offer:
    offer_id = UUID(f"01920000-0000-7000-8000-{n:012x}")
    return Offer(
        id=offer_id,
        display_no=n,
        source="linkedin",
        native_id=str(offer_id),
        title=title,
        company=company,
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{n}",
        snippet="text",
        fingerprint="0" * 16,
        hydration="snippet_only",
        first_seen_at="2026-10-02T06:00:00.000Z",
    )


def _stage(
    script: FakeRun, health: MemoryCareersHealth, registry: EmployerRegistry = REGISTRY
) -> ResolveStage:
    return ResolveStage(
        registry,
        FakeFetcher(script),
        MemoryResolutions(),
        index=index_employer,
        search=search_workday,
        postings=MemoryPostingReads(),
        read=read_posting,
        health=health,
    )


def _rows(health: MemoryCareersHealth) -> list[Row]:
    return [(r.employer, r.source, r.status.value, r.cause) for r in health.rows]


def _changed_thales() -> FakeRun:
    return FakeRun(pages={THALES_SITEMAP: fixture("no_postings_sitemap.xml")})


def test_a_changed_sitemap_is_degraded_and_emitted_once(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()
    stage = _stage(_changed_thales(), health)

    first = stage.run(_offer(n=1))
    stage.run(_offer(n=2, title="Ingénieur Cloud"))

    assert first is not None
    assert first.status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE
    assert _rows(health) == [("Thales", HealthSource.SITEMAP, "degraded", NO_POSTING_URLS)] * 2
    [entry] = sink.by_event(DEGRADED_EVENT)  # one streak, one event
    assert entry.payload == {"employer": "Thales", "source": "sitemap", "cause": NO_POSTING_URLS}
    assert [(d.employer, d.source, d.cause) for d in health.degraded_now()] == [
        ("Thales", HealthSource.SITEMAP, NO_POSTING_URLS)
    ]


def test_a_later_ok_read_clears_it(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()
    _stage(_changed_thales(), health).run(_offer(n=1))

    _stage(thales_run(), health).run(_offer(n=2))

    assert health.degraded_now() == []
    assert [r.status for r in health.rows] == [
        HealthStatus.DEGRADED,
        HealthStatus.OK,  # the sitemap
        HealthStatus.OK,  # the candidate's posting
    ]
    [recovered] = sink.by_event(RECOVERED_EVENT)
    assert recovered.payload == {
        "employer": "Thales",
        "source": "sitemap",
        "since": "2026-10-03T07:00:00.000Z",
    }


def test_a_new_streak_after_a_recovery_is_emitted_again(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()
    _stage(_changed_thales(), health).run(_offer(n=1))
    _stage(thales_run(), health).run(_offer(n=2))

    _stage(_changed_thales(), health).run(_offer(n=3))

    assert len(sink.by_event(DEGRADED_EVENT)) == 2


def test_an_empty_source_is_ok(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()

    _stage(FakeRun(pages={THALES_SITEMAP: urlset()}), health).run(_offer())

    assert _rows(health) == [("Thales", HealthSource.SITEMAP, "ok", None)]
    assert sink.by_event(DEGRADED_EVENT) == []


def test_an_unreachable_source_records_nothing(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()

    attempt = _stage(FakeRun(), health).run(_offer())  # every read is a 404

    assert attempt is not None
    assert attempt.status is ResolutionStatus.EMPLOYER_UNREACHABLE
    assert health.rows == []


TWIN = f"{THALES_POSTING}-Senior"
BROKEN_PAGE = fixture("postings/no_job_posting.html")


def _twins(
    first: bytes | FetchResult = BROKEN_PAGE, second: bytes | FetchResult = BROKEN_PAGE
) -> FakeRun:
    """A Thales sitemap listing two postings close to the Offer, whose pages answer as given."""
    return FakeRun(
        pages={THALES_SITEMAP: urlset(THALES_POSTING, TWIN), THALES_POSTING: first, TWIN: second}
    )


def _read_both(script: FakeRun, health: MemoryCareersHealth) -> ResolveStage:
    """Resolve the Offer (an index read, then rank 1's page), then read rank 2 (a rejection)."""
    stage = _stage(script, health)
    attempt = stage.run(_offer())
    assert attempt is not None
    assert len(attempt.candidates) == 2
    with FakeFetcher(script).run("b" * 16) as run:
        stage.read_rank(run, THALES, attempt, 2)
    return stage


def test_one_unreadable_posting_is_not_a_degraded_detail(sink: RecordingSink) -> None:
    script = thales_run()
    script.pages[THALES_POSTING] = BROKEN_PAGE
    health = MemoryCareersHealth()

    _stage(script, health).run(_offer())

    assert _rows(health) == [("Thales", HealthSource.SITEMAP, "ok", None)]
    assert sink.by_event(DEGRADED_EVENT) == []


def test_two_distinct_unreadable_postings_in_a_row_are_a_degraded_detail(
    sink: RecordingSink,
) -> None:
    health = MemoryCareersHealth()

    _read_both(_twins(), health)

    assert _rows(health) == [
        ("Thales", HealthSource.SITEMAP, "ok", None),
        ("Thales", HealthSource.DETAIL, "degraded", POSTING_UNPARSEABLE),
    ]
    [entry] = sink.by_event(DEGRADED_EVENT)
    assert entry.payload["source"] == "detail"
    assert "Architecte" not in sink.dumps()


def test_the_same_posting_twice_is_not_two_postings(sink: RecordingSink) -> None:
    script = thales_run()
    script.pages[THALES_POSTING] = BROKEN_PAGE
    health = MemoryCareersHealth()
    stage = _stage(script, health)
    attempt = stage.run(_offer())
    assert attempt is not None

    with FakeFetcher(script).run("b" * 16) as run:
        stage.read_rank(run, THALES, attempt, 1)

    assert [r.source for r in health.rows] == [HealthSource.SITEMAP]


@pytest.mark.parametrize(
    "second",
    [
        ok(  # a JobPosting with no text: empty_description
            TWIN,
            b'<script type="application/ld+json">'
            b'{"@type": "JobPosting", "description": ""}</script>',
        ),
        failed(TWIN, FetchStatus.NETWORK_ERROR),
    ],
)
def test_a_read_that_does_not_count_neither_counts_nor_resets(
    sink: RecordingSink, second: FetchResult
) -> None:
    health = MemoryCareersHealth()

    _read_both(_twins(second=second), health)

    assert [r.source for r in health.rows] == [HealthSource.SITEMAP]


def test_a_posting_no_longer_listed_never_counts(sink: RecordingSink) -> None:
    stage = _stage(FakeRun(), MemoryCareersHealth())
    withdrawn = PostingRead(TWIN, ReadStatus.UNPARSEABLE, cause=POSTING_NOT_LISTED)

    for _ in range(3):
        stage._observe_detail(THALES, withdrawn, "a" * 16)  # noqa: SLF001

    assert sink.by_event(DEGRADED_EVENT) == []


def test_an_ok_posting_read_resets_the_count(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()

    _read_both(_twins(second=THALES_PAGE), health)

    assert _rows(health) == [
        ("Thales", HealthSource.SITEMAP, "ok", None),
        ("Thales", HealthSource.DETAIL, "ok", None),
    ]


def test_two_unreadable_postings_across_two_overnight_resolutions_are_a_degraded_detail(
    sink: RecordingSink,
) -> None:
    cloud = "https://careers.thalesgroup.com/fr/fr/job/R0289999/Ingenieur-Cloud-Souverain"
    script = FakeRun(
        pages={
            THALES_SITEMAP: urlset(THALES_POSTING, cloud),
            THALES_POSTING: BROKEN_PAGE,
            cloud: BROKEN_PAGE,
        }
    )
    health = MemoryCareersHealth()
    stage = _stage(script, health)

    stage.run(_offer(n=1, title="Architecte IA"))  # index ok, posting 1 unreadable
    stage.run(_offer(n=2, title="Ingénieur Cloud Souverain"))  # index ok, posting 2 unreadable

    assert _rows(health) == [
        ("Thales", HealthSource.SITEMAP, "ok", None),
        ("Thales", HealthSource.SITEMAP, "ok", None),
        ("Thales", HealthSource.DETAIL, "degraded", POSTING_UNPARSEABLE),
    ]
    assert [(d.source, d.cause) for d in health.degraded_now()] == [
        (HealthSource.DETAIL, POSTING_UNPARSEABLE)
    ]


def test_an_ok_index_read_keeps_the_alarm_while_the_count_shows_the_reader_broken(
    sink: RecordingSink,
) -> None:
    health = MemoryCareersHealth()
    stage = _read_both(_twins(), health)  # detail degraded, two postings counted

    stage._clear_detail(THALES, "c" * 16)  # noqa: SLF001 - an ok index read, alone

    assert [(d.source, d.cause) for d in health.degraded_now()] == [
        (HealthSource.DETAIL, POSTING_UNPARSEABLE)
    ]
    assert sink.by_event(RECOVERED_EVENT) == []


def test_an_ok_index_read_clears_an_alarm_left_without_its_count(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()
    _read_both(_twins(), health)  # detail degraded
    restarted = _stage(FakeRun(), health)  # a new stage: the count is gone

    restarted._clear_detail(THALES, "c" * 16)  # noqa: SLF001 - an ok index read, alone

    assert health.degraded_now() == []
    assert _rows(health)[-1] == ("Thales", HealthSource.DETAIL, "ok", None)
    [recovered] = sink.by_event(RECOVERED_EVENT)
    assert recovered.payload["source"] == "detail"


def test_repeated_resolutions_with_the_reader_broken_keep_one_quiet_streak(
    sink: RecordingSink,
) -> None:
    titles = ["Architecte IA", "Ingenieur Cloud Souverain", "Chef De Projet Data", "Expert RAG"]
    urls = [
        f"https://careers.thalesgroup.com/fr/fr/job/R{n}/{t.replace(' ', '-')}"
        for n, t in enumerate(titles)
    ]
    pages = {THALES_SITEMAP: urlset(*urls), **dict.fromkeys(urls, BROKEN_PAGE)}
    health = MemoryCareersHealth()
    stage = _stage(FakeRun(pages=pages), health)

    for n, title in enumerate(titles, start=1):
        stage.run(_offer(n=n, title=title))

    assert len(sink.by_event(DEGRADED_EVENT)) == 1
    assert sink.by_event(RECOVERED_EVENT) == []
    assert ("Thales", HealthSource.DETAIL, "ok", None) not in _rows(health)
    assert [d.source for d in health.degraded_now()] == [HealthSource.DETAIL]


def test_an_ok_index_read_then_an_ok_posting_clear_the_detail(sink: RecordingSink) -> None:
    health = MemoryCareersHealth()
    _read_both(_twins(), health)

    _stage(thales_run(), health).run(_offer(n=2))

    assert health.degraded_now() == []
    assert ("Thales", HealthSource.DETAIL, "ok", None) in _rows(health)
    [recovered] = sink.by_event(RECOVERED_EVENT)
    assert recovered.payload["source"] == "detail"


def test_a_health_store_failure_never_stops_the_resolution(sink: RecordingSink) -> None:
    health = MemoryCareersHealth(fail=StoreUnavailable("the store failed"))

    attempt = _stage(_changed_thales(), health).run(_offer())

    assert attempt is not None
    assert attempt.status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE
    [entry] = sink.by_event(HEALTH_FAILED_EVENT)
    assert (entry.level, entry.payload["source"]) == ("error", "sitemap")
    assert "the store failed" not in sink.dumps()


def test_a_health_read_failure_on_an_ok_index_never_stops_the_resolution(
    sink: RecordingSink,
) -> None:
    health = MemoryCareersHealth(fail=StoreUnavailable("the store failed"))

    attempt = _stage(thales_run(), health).run(_offer())

    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert {e.payload["source"] for e in sink.by_event(HEALTH_FAILED_EVENT)} == {
        "sitemap",
        "detail",
    }


def test_an_unreachable_posting_records_nothing_for_the_detail(sink: RecordingSink) -> None:
    script = thales_run()
    script.pages[THALES_POSTING] = failed(THALES_POSTING, FetchStatus.NETWORK_ERROR)
    health = MemoryCareersHealth()

    _stage(script, health).run(_offer())

    assert [r.source for r in health.rows] == [HealthSource.SITEMAP]


def test_a_changed_board_is_degraded_wrong_shape(sink: RecordingSink) -> None:
    body = json.dumps({"jobs": [{"name": "AI Architect", "url": "https://x/1"}]}).encode()
    health = MemoryCareersHealth()
    stage = _stage(FakeRun(pages={GREENHOUSE_LIST: body}), health, EmployerRegistry((GREENHOUSE,)))

    stage.run(_offer(company="Acme"))

    assert _rows(health) == [("Acme", HealthSource.BOARD, "degraded", WRONG_SHAPE)]


def _workday(search: FetchResult | None) -> FakeRun:
    """Accenture's sitemaps list one posting; the search answers ``search``, a timeout if None."""

    def answer(call: SearchCall) -> FetchResult:
        return search if search is not None else failed("https://x", FetchStatus.NETWORK_ERROR)

    return FakeRun(
        pages={ACCENTURE_SITEMAP: urlset(SITEMAP_POSTING), LEADERSHIP_SITEMAP: urlset()},
        search_answer=answer,
    )


def test_a_changed_search_is_degraded_and_the_sitemap_is_used_alone(sink: RecordingSink) -> None:
    jobs = [{"title": "Architecte IA", "path": "/job/Paris/x"} for _ in range(12)]
    changed = ok("https://x", json.dumps({"total": 12, "jobPostings": jobs}).encode())
    health = MemoryCareersHealth()
    stage = _stage(_workday(changed), health, EmployerRegistry((ACCENTURE,)))

    attempt = stage.run(_offer(company="Accenture", title="Architecte IA"))

    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert attempt.cause is None  # the search's problem is its own health, not the attempt's
    assert [c.url for c in attempt.candidates] == [SITEMAP_POSTING]
    assert _rows(health)[:2] == [
        ("Accenture", HealthSource.SITEMAP, "ok", None),
        ("Accenture", HealthSource.CXS, "degraded", NO_PARSED_POSTINGS),
    ]
    assert [(d.source, d.cause) for d in health.degraded_now()] == [
        (HealthSource.CXS, NO_PARSED_POSTINGS)
    ]  # two sources, one degraded: only cxs is listed


def test_an_unreachable_search_records_nothing_and_the_sitemap_is_used_alone(
    sink: RecordingSink,
) -> None:
    health = MemoryCareersHealth()
    stage = _stage(_workday(None), health, EmployerRegistry((ACCENTURE,)))

    attempt = stage.run(_offer(company="Accenture", title="Architecte IA"))

    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert [r.source for r in health.rows if r.source is not HealthSource.DETAIL] == [
        HealthSource.SITEMAP
    ]


def test_an_unreachable_search_and_nothing_in_the_sitemap_fall_to_the_paste(
    sink: RecordingSink,
) -> None:
    stage = _stage(_workday(None), MemoryCareersHealth(), EmployerRegistry((ACCENTURE,)))

    attempt = stage.run(_offer(company="Accenture", title="Directeur Financier"))

    assert attempt is not None
    assert attempt.status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE


def test_an_ok_search_is_merged(sink: RecordingSink) -> None:
    body = {
        "total": 1,
        "jobPostings": [{"title": "AI Architect", "externalPath": "/job/Paris/AI-Architect_R9"}],
    }
    health = MemoryCareersHealth()
    script = _workday(ok("https://x", json.dumps(body).encode()))
    stage = _stage(script, health, EmployerRegistry((ACCENTURE,)))

    attempt = stage.run(_offer(company="Accenture", title="AI Architect"))

    assert attempt is not None
    assert attempt.candidates[0].url == CXS_POSTING
    assert ("Accenture", HealthSource.CXS, "ok", None) in _rows(health)


def test_without_a_health_store_nothing_is_recorded(sink: RecordingSink) -> None:
    stage = ResolveStage(
        REGISTRY,
        FakeFetcher(_changed_thales()),
        MemoryResolutions(),
        index=index_employer,
        search=search_workday,
    )

    stage.run(_offer())

    assert sink.by_event(DEGRADED_EVENT) == []
