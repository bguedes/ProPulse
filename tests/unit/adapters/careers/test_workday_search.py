"""Story 8.3a: Workday's ``/wday/cxs`` search, paged and bounded, read through a scripted run.

The page shape is a hand-written fixture of what the search answers (contract-tested here, since
the endpoint is undocumented). No network is used.
"""

import json

import pytest

from propulse.adapters.careers.workday_search import parse_page, search, search_text
from propulse.domain.careers import (
    INVALID_JSON,
    NO_PARSED_POSTINGS,
    NOT_REGISTERED,
    SOURCE_EMPTY,
    TRUNCATED,
    WRONG_SHAPE,
    FetchResult,
    FetchStatus,
    IndexStatus,
    PostingRef,
)
from propulse.domain.employers import AtsKind, Employer
from tests.unit.adapters.careers.readers import (
    ACCENTURE,
    BCG,
    WORKDAY_HOST,
    FakeRun,
    SearchCall,
    failed,
    fixture,
    ok,
)

SITE = "AccentureCareers"
SEARCH = f"https://{WORKDAY_HOST}/wday/cxs/accenture/{SITE}/jobs"


def _page(total: int, count: int, start: int = 0) -> bytes:
    jobs = [
        {
            "title": f"Architect {start + n}",
            "externalPath": f"/job/Paris/Architect-{start + n}_R{start + n}",
            "locationsText": "Paris",
        }
        for n in range(count)
    ]
    return json.dumps({"total": total, "jobPostings": jobs}).encode()


def _paged(total: int, *, later_total: int | None = None) -> FakeRun:
    """A search with ``total`` postings, 20 a page; later pages announce ``later_total``."""

    def answer(call: SearchCall) -> FetchResult:
        offset = call[4]
        count = max(0, min(20, total - offset))
        announced = total if offset == 0 or later_total is None else later_total
        return ok(SEARCH, _page(announced, count, offset))

    return FakeRun(search_answer=answer)


def test_a_search_posts_for_the_registry_site_and_reads_title_location_and_url() -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, fixture("workday_search_page.json")))

    result = search(run, ACCENTURE, SITE, "AI Architect")

    assert run.searches == [(WORKDAY_HOST, "accenture", SITE, "AI Architect", 0)]
    assert result.status is IndexStatus.OK
    assert result.cause is None
    assert result.postings == (
        PostingRef(
            "AI Architect",
            "Paris",
            f"https://{WORKDAY_HOST}/{SITE}/job/Paris/AI-Architect_R00333731",
        ),
        PostingRef(
            "Generative AI Solution Architect",
            "2 Locations",
            f"https://{WORKDAY_HOST}/{SITE}/job/Paris/Generative-AI-Solution-Architect_R00340099",
        ),
    )


def test_pages_are_read_until_total() -> None:
    run = _paged(45)

    result = search(run, ACCENTURE, SITE, "Architect")

    assert [call[4] for call in run.searches] == [0, 20, 40]
    assert result.status is IndexStatus.OK
    assert result.cause is None
    assert len(result.postings) == 45


def test_a_search_beyond_five_pages_stops_and_says_truncated() -> None:
    run = _paged(240)

    result = search(run, ACCENTURE, SITE, "Architect")

    assert [call[4] for call in run.searches] == [0, 20, 40, 60, 80]
    assert (result.status, result.cause) == (IndexStatus.OK, TRUNCATED)
    assert len(result.postings) == 100


def test_exactly_five_full_pages_are_not_truncated() -> None:
    run = _paged(100)

    result = search(run, ACCENTURE, SITE, "Architect")

    assert len(run.searches) == 5
    assert (result.status, result.cause) == (IndexStatus.OK, None)


def test_the_first_pages_total_holds_when_later_pages_announce_zero() -> None:
    run = _paged(30, later_total=0)

    result = search(run, ACCENTURE, SITE, "Architect")

    assert [call[4] for call in run.searches] == [0, 20]
    assert len(result.postings) == 30


def test_a_short_page_ends_the_search_whatever_total_says() -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, _page(500, 3)))

    result = search(run, ACCENTURE, SITE, "Architect")

    assert len(run.searches) == 1
    assert (result.status, result.cause) == (IndexStatus.OK, None)


def test_no_result_is_a_quiet_empty() -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, _page(0, 0)))

    result = search(run, ACCENTURE, SITE, "Quantum Chef")

    assert (result.status, result.cause) == (IndexStatus.EMPTY, SOURCE_EMPTY)


@pytest.mark.parametrize("status", [FetchStatus.ROBOTS_DISALLOWED, FetchStatus.HOST_REFUSED])
def test_a_page_that_cannot_be_read_ends_the_search_and_keeps_what_was_found(
    status: FetchStatus,
) -> None:
    def answer(call: SearchCall) -> FetchResult:
        return ok(SEARCH, _page(60, 20)) if call[4] == 0 else failed(SEARCH, status)

    run = FakeRun(search_answer=answer)

    result = search(run, ACCENTURE, SITE, "Architect")

    assert [call[4] for call in run.searches] == [0, 20]  # nothing more is sent
    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, status.value)
    assert len(result.postings) == 20


@pytest.mark.parametrize(
    ("body", "cause"),
    [
        (b"<html>maintenance</html>", INVALID_JSON),
        (b"[]", WRONG_SHAPE),
        (b'{"total": "2", "jobPostings": []}', WRONG_SHAPE),
        (b'{"total": true, "jobPostings": []}', WRONG_SHAPE),
        (b'{"total": 2}', WRONG_SHAPE),
        (
            b'{"total": 1, "jobPostings": [{"title": "A", "externalPath": "job/x"}]}',
            NO_PARSED_POSTINGS,
        ),
        (
            b'{"total": 1, "jobPostings": [{"title": "A", "externalPath": "//evil/x"}]}',
            NO_PARSED_POSTINGS,
        ),
        (
            b'{"total": 1, "jobPostings": [{"title": "A", "externalPath": "/a b"}]}',
            NO_PARSED_POSTINGS,
        ),
        (b'{"total": 1, "jobPostings": [{"externalPath": "/job/x"}]}', NO_PARSED_POSTINGS),
        (
            b'{"total": 1, "jobPostings": [{"title": "A", "externalPath": "/job/\\u0007x"}]}',
            NO_PARSED_POSTINGS,
        ),
        (b'{"total": 1, "jobPostings": ["x"]}', NO_PARSED_POSTINGS),
    ],
)
def test_an_answer_of_another_shape_is_unparseable(body: bytes, cause: str) -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, body))

    result = search(run, ACCENTURE, SITE, "Architect")

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, cause)
    assert result.degraded
    assert len(run.searches) == 1


def test_a_posting_without_location_has_none() -> None:
    body = b'{"total": 1, "jobPostings": [{"title": "A", "externalPath": "/job/x"}]}'

    parsed = parse_page(body, WORKDAY_HOST, SITE)

    assert parsed == (1, 1, (PostingRef("A", None, f"https://{WORKDAY_HOST}/{SITE}/job/x"),))


@pytest.mark.parametrize(
    ("employer", "site"),
    [
        (ACCENTURE, "AvanadeCareers"),
        (BCG, SITE),
        (Employer(name="X", aliases=("X",), kind=AtsKind.WORKDAY, sites=(SITE,)), SITE),
    ],
)
def test_an_undeclared_site_is_refused_and_nothing_is_sent(employer: Employer, site: str) -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, _page(1, 1)))

    result = search(run, employer, site, "Architect")

    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, NOT_REGISTERED)
    assert run.searches == []


@pytest.mark.parametrize(
    ("text", "sent"),
    [
        ("  AI   Architect \n", "AI Architect"),
        ("AI\x00Architect\tLead", "AI Architect Lead"),
        ("x" * 250, "x" * 200),
        ("", ""),
    ],
)
def test_the_search_text_is_one_printable_line_of_at_most_200(text: str, sent: str) -> None:
    assert search_text(text) == sent
    assert search_text(text).isprintable()


@pytest.mark.parametrize("text", ["", "   ", "\x00\t\n"])
def test_a_text_that_reads_as_nothing_sends_nothing(text: str) -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, _page(1, 1)))

    result = search(run, ACCENTURE, SITE, text)

    assert (result.status, result.cause) == (IndexStatus.EMPTY, SOURCE_EMPTY)
    assert run.searches == []


def test_a_total_without_any_listed_job_is_no_parsed_postings() -> None:
    run = FakeRun(search_answer=lambda call: ok(SEARCH, b'{"total": 12, "jobPostings": []}'))

    result = search(run, ACCENTURE, SITE, "Architect")

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS)
    assert result.degraded


def test_a_first_page_of_unreadable_jobs_asks_no_further_page() -> None:
    jobs = [{"title": f"A{n}", "path": f"/job/{n}"} for n in range(20)]
    body = json.dumps({"total": 45, "jobPostings": jobs}).encode()
    run = FakeRun(search_answer=lambda call: ok(SEARCH, body))

    result = search(run, ACCENTURE, SITE, "Architect")

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS)
    assert len(run.searches) == 1


def test_a_later_page_of_unreadable_jobs_makes_the_search_unparseable() -> None:
    def answer(call: SearchCall) -> FetchResult:
        if call[4] == 0:
            return ok(SEARCH, _page(45, 20))
        jobs = [{"title": f"A{n}", "path": f"/job/{n}"} for n in range(20)]
        return ok(SEARCH, json.dumps({"total": 45, "jobPostings": jobs}).encode())

    run = FakeRun(search_answer=answer)

    result = search(run, ACCENTURE, SITE, "Architect")

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS)
    assert len(result.postings) == 20  # the first page's, kept; nothing more is asked
    assert [call[4] for call in run.searches] == [0, 20]
