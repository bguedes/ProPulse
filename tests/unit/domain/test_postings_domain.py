"""A posting read's outcome (story 8.4a): the cap, the apply URL rule, the statuses."""

import pytest

from propulse.domain.postings import (
    MAX_DESCRIPTION_LENGTH,
    ReadStatus,
    posting_read_run_key,
    read_ok,
    read_unparseable,
    read_unreachable,
)
from propulse.pipeline.manual_offer import MAX_TEXT_LENGTH

URL = "https://careers.example.com/job/1"


def test_an_ok_read_keeps_an_https_apply_url() -> None:
    read = read_ok(URL, "  Text  ", "https://apply.example.com/1")

    assert (read.status, read.description, read.apply_url, read.cause) == (
        ReadStatus.OK,
        "Text",
        "https://apply.example.com/1",
        None,
    )
    assert read.description_length == 4


@pytest.mark.parametrize(
    "apply_url", [None, "http://apply.example.com", "https://", "https://a b", "https://a\x00", "x"]
)
def test_any_other_apply_url_falls_back_to_the_candidate(apply_url: str | None) -> None:
    assert read_ok(URL, "Text", apply_url).apply_url == URL


def test_blank_text_is_an_empty_description() -> None:
    read = read_ok(URL, " \n ", "https://apply.example.com")

    assert (read.status, read.description, read.apply_url) == (
        ReadStatus.EMPTY_DESCRIPTION,
        None,
        None,
    )
    assert read.description_length == 0


def test_the_cap_is_the_paste_cap() -> None:
    assert MAX_TEXT_LENGTH == MAX_DESCRIPTION_LENGTH == 100_000
    assert read_ok(URL, "y" * 100_001, None).description_length == MAX_DESCRIPTION_LENGTH


def test_failed_reads_carry_their_cause() -> None:
    assert read_unreachable(URL, "http_error").cause == "http_error"
    assert read_unparseable(URL, "invalid_json").status is ReadStatus.UNPARSEABLE


def test_the_read_run_key_is_sixteen_hex_and_stable() -> None:
    key = posting_read_run_key("0123456789abcdef")

    assert key == posting_read_run_key("0123456789abcdef")
    assert len(key) == 16
    assert int(key, 16) >= 0
    assert key != "0123456789abcdef"
