"""Story 8.3a: Greenhouse, Lever and Ashby boards become the postings they list.

Hand-written fixtures in the documented shapes, read through a scripted run. No network is used.
"""

import json

import pytest

from propulse.adapters.careers.boards import ashby_url, greenhouse_url, lever_url, read_board
from propulse.domain.careers import (
    INVALID_JSON,
    NOT_REGISTERED,
    SOURCE_EMPTY,
    WRONG_SHAPE,
    FetchStatus,
    IndexStatus,
    PostingRef,
)
from propulse.domain.employers import AtsKind, Employer
from tests.unit.adapters.careers.readers import (
    ASHBY,
    BCG,
    GREENHOUSE,
    LEVER,
    FakeRun,
    failed,
    fixture,
)

GREENHOUSE_LIST = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
LEVER_LIST = "https://api.lever.co/v0/postings/acme?mode=json"
ASHBY_LIST = "https://api.ashbyhq.com/posting-api/job-board/acme"
LISTS = {
    AtsKind.GREENHOUSE: (GREENHOUSE, GREENHOUSE_LIST),
    AtsKind.LEVER: (LEVER, LEVER_LIST),
    AtsKind.ASHBY: (ASHBY, ASHBY_LIST),
}


def test_the_documented_list_urls() -> None:
    assert greenhouse_url("acme") == GREENHOUSE_LIST
    assert lever_url("acme") == LEVER_LIST
    assert ashby_url("acme") == ASHBY_LIST
    assert greenhouse_url("a/b?c") == "https://boards-api.greenhouse.io/v1/boards/a%2Fb%3Fc/jobs"


def test_a_greenhouse_board_gives_title_location_and_public_url() -> None:
    run = FakeRun(pages={GREENHOUSE_LIST: fixture("greenhouse_jobs.json")})

    result = read_board(run, GREENHOUSE)

    assert result.status is IndexStatus.OK
    assert result.employer == "Acme"
    assert result.postings == (
        PostingRef(
            "Senior Solutions Architect, GenAI",
            "Paris, France",
            "https://boards.greenhouse.io/acme/jobs/4012345",
        ),
        PostingRef(
            "Data Platform Engineer", None, "https://boards.greenhouse.io/acme/jobs/4012346"
        ),
    )
    assert run.reads == [GREENHOUSE_LIST]


def test_a_lever_board_gives_title_location_and_public_url() -> None:
    run = FakeRun(pages={LEVER_LIST: fixture("lever_postings.json")})

    result = read_board(run, LEVER)

    assert result.status is IndexStatus.OK
    assert [(p.title, p.location) for p in result.postings] == [
        ("AI Solutions Architect", "Remote - Europe"),
        ("Office Manager", None),
    ]
    assert result.postings[0].url == (
        "https://jobs.lever.co/acme/5b1f0e2a-0000-4000-8000-000000000001"
    )


def test_an_ashby_board_gives_title_location_and_public_url() -> None:
    run = FakeRun(pages={ASHBY_LIST: fixture("ashby_jobs.json")})

    result = read_board(run, ASHBY)

    assert result.postings == (
        PostingRef(
            "Forward Deployed Engineer, GenAI",
            "Paris",
            "https://jobs.ashbyhq.com/acme/0d2c6c1e-0000-4000-8000-000000000001",
        ),
    )


@pytest.mark.parametrize("kind", sorted(LISTS))
@pytest.mark.parametrize(
    "body",
    [b"<html>Not found</html>", b"\xff\xfe", b"[" * 100_000],
    ids=["html", "not-utf8", "too-deep"],
)
def test_a_body_that_is_not_json_is_unparseable(kind: AtsKind, body: bytes) -> None:
    employer, url = LISTS[kind]
    run = FakeRun(pages={url: body})

    result = read_board(run, employer)

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, INVALID_JSON)
    assert result.degraded


@pytest.mark.parametrize(
    ("kind", "document"),
    [
        (AtsKind.GREENHOUSE, []),
        (AtsKind.GREENHOUSE, {"jobs": {}}),
        (AtsKind.LEVER, {"postings": []}),
        (AtsKind.ASHBY, {"jobs": "none"}),
        (AtsKind.ASHBY, "jobs"),
    ],
)
def test_json_of_the_wrong_shape_is_unparseable(kind: AtsKind, document: object) -> None:
    employer, url = LISTS[kind]
    run = FakeRun(pages={url: json.dumps(document).encode()})

    result = read_board(run, employer)

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, WRONG_SHAPE)


def test_jobs_none_of_which_has_a_title_and_https_url_are_unparseable() -> None:
    jobs = [
        "a string",
        {"title": "", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1"},
        {"title": "Lead", "absolute_url": "http://boards.greenhouse.io/acme/jobs/2"},
        {"title": "Lead", "absolute_url": "https://boards.greenhouse.io/a b"},
        {"title": "Lead", "absolute_url": "https://boards.greenhouse.io/a\u0000b"},
        {"title": 7, "absolute_url": "https://boards.greenhouse.io/acme/jobs/3"},
        {"title": "Lead", "location": "Paris"},
    ]
    run = FakeRun(pages={GREENHOUSE_LIST: json.dumps({"jobs": jobs}).encode()})

    result = read_board(run, GREENHOUSE)

    assert (result.status, result.cause) == (IndexStatus.UNPARSEABLE, WRONG_SHAPE)


def test_one_job_without_a_url_is_skipped_when_others_read() -> None:
    jobs = [
        {"title": "Lead", "location": {"name": "Paris"}},
        {"title": "Architect", "location": "Paris", "absolute_url": "https://g.io/1"},
        {"title": "Architect", "absolute_url": "https://g.io/1"},
    ]
    run = FakeRun(pages={GREENHOUSE_LIST: json.dumps({"jobs": jobs}).encode()})

    result = read_board(run, GREENHOUSE)

    assert result.postings == (PostingRef("Architect", None, "https://g.io/1"),)


@pytest.mark.parametrize("kind", sorted(LISTS))
def test_an_empty_board_is_a_quiet_empty(kind: AtsKind) -> None:
    employer, url = LISTS[kind]
    body = b"[]" if kind is AtsKind.LEVER else b'{"jobs": []}'
    run = FakeRun(pages={url: body})

    result = read_board(run, employer)

    assert (result.status, result.cause) == (IndexStatus.EMPTY, SOURCE_EMPTY)
    assert not result.degraded


@pytest.mark.parametrize("status", [FetchStatus.HTTP_ERROR, FetchStatus.ROBOTS_UNAVAILABLE])
def test_a_board_that_cannot_be_read_is_unreachable(status: FetchStatus) -> None:
    run = FakeRun(pages={GREENHOUSE_LIST: failed(GREENHOUSE_LIST, status)})

    result = read_board(run, GREENHOUSE)

    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, status.value)
    assert run.reads == [GREENHOUSE_LIST]


@pytest.mark.parametrize(
    "employer",
    [BCG, Employer(name="Acme", aliases=("Acme",), kind=AtsKind.LEVER)],
)
def test_an_entry_without_a_board_sends_nothing(employer: Employer) -> None:
    run = FakeRun()

    result = read_board(run, employer)

    assert (result.status, result.cause) == (IndexStatus.UNREACHABLE, NOT_REGISTERED)
    assert run.reads == []
