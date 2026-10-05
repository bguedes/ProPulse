"""Story 8.6a: one public board probed by slug, on its documented endpoints only."""

from datetime import UTC, datetime

import pytest

from propulse.adapters.careers import board_list_url, board_name, probe_board
from propulse.adapters.careers.probe import greenhouse_board_url, retry_after_seconds
from propulse.domain.careers import FetchResult, FetchStatus
from propulse.domain.employers import AtsKind
from propulse.domain.registry_proposals import BoardStatus
from tests.unit.adapters.careers.captured import CAPTURED
from tests.unit.adapters.careers.readers import FakeRun

LEVER_LIST = "https://api.lever.co/v0/postings/adventureworks?mode=json"
GREENHOUSE_LIST = "https://boards-api.greenhouse.io/v1/boards/litware/jobs"
GREENHOUSE_BOARD = "https://boards-api.greenhouse.io/v1/boards/litware"
ASHBY_LIST = "https://api.ashbyhq.com/posting-api/job-board/wideworldimporters"
NOW = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)


def test_the_list_urls_are_the_three_documented_endpoints() -> None:
    assert board_list_url(AtsKind.LEVER, "adventureworks") == LEVER_LIST
    assert board_list_url(AtsKind.GREENHOUSE, "litware") == GREENHOUSE_LIST
    assert board_list_url(AtsKind.ASHBY, "wideworldimporters") == ASHBY_LIST
    assert board_list_url(AtsKind.WORKDAY, "x") is None
    assert greenhouse_board_url("litware") == GREENHOUSE_BOARD
    assert board_list_url(AtsKind.LEVER, "a/b?c") == (
        "https://api.lever.co/v0/postings/a%2Fb%3Fc?mode=json"
    )


@pytest.mark.parametrize(
    ("kind", "slug", "url", "captured"),
    [
        (AtsKind.LEVER, "adventureworks", LEVER_LIST, "lever_board.json"),
        (AtsKind.GREENHOUSE, "litware", GREENHOUSE_LIST, "greenhouse_board.json"),
        (AtsKind.ASHBY, "wideworldimporters", ASHBY_LIST, "ashby_board.json"),
    ],
)
def test_a_board_that_answers_its_list_is_found_with_its_postings(
    kind: AtsKind, slug: str, url: str, captured: str
) -> None:
    run = FakeRun(pages={url: (CAPTURED / captured).read_bytes()})

    read = probe_board(run, kind, slug)

    assert read.status is BoardStatus.FOUND
    assert read.postings
    assert all(posting.url.startswith("https://") for posting in read.postings)
    assert run.reads == [url]  # one GET, of the documented list path alone
    assert run.accepts == [None]


def test_an_empty_board_is_found_with_no_posting() -> None:
    read = probe_board(
        FakeRun(pages={GREENHOUSE_LIST: b'{"jobs": []}'}), AtsKind.GREENHOUSE, "litware"
    )

    assert read.status is BoardStatus.FOUND
    assert read.postings == ()


def test_a_404_is_not_found() -> None:
    read = probe_board(FakeRun(), AtsKind.GREENHOUSE, "nosuchboard")

    assert (read.status, read.cause, read.stop_host) == (BoardStatus.NOT_FOUND, "http_404", False)


def test_json_that_is_not_the_list_is_not_found() -> None:
    run = FakeRun(pages={LEVER_LIST: b'{"ok": false, "error": "Document not found"}'})

    read = probe_board(run, AtsKind.LEVER, "adventureworks")

    assert (read.status, read.cause) == (BoardStatus.NOT_FOUND, "wrong_shape")


def test_jobs_present_that_none_parse_is_unreachable_not_absent() -> None:
    run = FakeRun(pages={GREENHOUSE_LIST: b'{"jobs": [{"name": "no title, no url"}]}'})

    read = probe_board(run, AtsKind.GREENHOUSE, "litware")

    assert (read.status, read.cause) == (BoardStatus.UNREACHABLE, "no_parsed_postings")
    assert not read.stop_host


@pytest.mark.parametrize(
    ("body", "cause"), [(b"<html>maintenance</html>", "invalid_json"), (b"", "empty_body")]
)
def test_a_body_that_is_not_json_or_absent_is_unreachable(body: bytes, cause: str) -> None:
    run = FakeRun(pages={LEVER_LIST: FetchResult(LEVER_LIST, FetchStatus.OK, body=body)})

    read = probe_board(run, AtsKind.LEVER, "adventureworks")

    assert (read.status, read.cause, read.stop_host) == (BoardStatus.UNREACHABLE, cause, False)


@pytest.mark.parametrize("code", [429, 500, 502, 503])
def test_a_429_or_a_5xx_stops_the_host_and_backs_off(code: int) -> None:
    answer = FetchResult(
        GREENHOUSE_LIST, FetchStatus.HTTP_ERROR, http_status=code, retry_after="120"
    )

    read = probe_board(FakeRun(pages={GREENHOUSE_LIST: answer}), AtsKind.GREENHOUSE, "litware")

    assert (read.status, read.cause) == (BoardStatus.UNREACHABLE, f"http_{code}")
    assert read.stop_host and read.backoff
    assert (read.http_status, read.retry_after_s) == (code, 120.0)


def test_retry_after_reads_seconds_or_a_date() -> None:
    assert retry_after_seconds("30", NOW) == 30.0
    assert retry_after_seconds("Mon, 05 Oct 2026 04:00:00 GMT", NOW) == 3600.0
    assert retry_after_seconds("Mon, 05 Oct 2026 02:00:00 GMT", NOW) == 0.0
    assert retry_after_seconds("soon", NOW) is None
    assert retry_after_seconds(None, NOW) is None


def test_another_http_error_is_unreachable_without_stopping() -> None:
    answer = FetchResult(GREENHOUSE_LIST, FetchStatus.HTTP_ERROR, http_status=403)
    read = probe_board(FakeRun(pages={GREENHOUSE_LIST: answer}), AtsKind.GREENHOUSE, "litware")

    assert read.status is BoardStatus.UNREACHABLE
    assert not read.stop_host and not read.backoff


@pytest.mark.parametrize(
    ("status", "stops"),
    [
        (FetchStatus.ROBOTS_UNAVAILABLE, True),
        (FetchStatus.ROBOTS_DISALLOWED, True),
        (FetchStatus.CAP_REACHED, True),
        (FetchStatus.NETWORK_ERROR, True),  # a timeout too: the fetcher names it so
        (FetchStatus.REDIRECT_REFUSED, False),
        (FetchStatus.HOST_REFUSED, False),
    ],
)
def test_a_read_that_did_not_happen_is_unreachable(status: FetchStatus, stops: bool) -> None:
    run = FakeRun(pages={ASHBY_LIST: FetchResult(ASHBY_LIST, status)})

    read = probe_board(run, AtsKind.ASHBY, "wideworldimporters")

    assert (read.status, read.cause, read.stop_host) == (
        BoardStatus.UNREACHABLE,
        status.value,
        stops,
    )
    assert not read.backoff


def test_a_kind_without_a_public_board_sends_nothing() -> None:
    run = FakeRun()

    assert probe_board(run, AtsKind.WORKDAY, "accenture").status is BoardStatus.UNREACHABLE
    assert run.reads == []


def test_greenhouse_gives_its_boards_name_and_the_others_send_nothing() -> None:
    run = FakeRun(pages={GREENHOUSE_BOARD: b'{"name": "  Litware  ", "content": "<p>Hi</p>"}'})

    assert board_name(run, AtsKind.GREENHOUSE, "litware") == "Litware"
    assert run.reads == [GREENHOUSE_BOARD]
    assert board_name(run, AtsKind.LEVER, "litware") is None
    assert board_name(run, AtsKind.ASHBY, "litware") is None
    assert run.reads == [GREENHOUSE_BOARD]


@pytest.mark.parametrize("body", [b"not json", b'{"title": "x"}', b'{"name": 3}', b"[]"])
def test_a_board_without_a_usable_name_has_none(body: bytes) -> None:
    run = FakeRun(pages={GREENHOUSE_BOARD: body})

    assert board_name(run, AtsKind.GREENHOUSE, "litware") is None
    assert board_name(FakeRun(), AtsKind.GREENHOUSE, "litware") is None  # a 404
