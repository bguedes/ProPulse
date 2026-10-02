"""Story 8.2: a read's named status and a host's tally are plain, frozen values."""

import dataclasses

import pytest

from propulse.domain.careers import (
    NESTED_INDEX_SKIPPED,
    NO_POSTING_URLS,
    SOURCE_EMPTY,
    TRUNCATED,
    FetchResult,
    FetchStatus,
    HostTally,
    IndexResult,
    IndexStatus,
    PostingRef,
    merge_index_results,
    unique_postings,
)


def test_the_statuses_are_the_spec_names() -> None:
    assert [status.value for status in FetchStatus] == [
        "ok",
        "host_refused",
        "robots_disallowed",
        "robots_unavailable",
        "cap_reached",
        "redirect_refused",
        "http_error",
        "network_error",
        "too_large",
    ]


def test_a_result_is_frozen_and_only_ok_is_ok() -> None:
    result = FetchResult("https://a.example/x", FetchStatus.OK, body=b"x")

    assert result.ok
    assert not FetchResult("https://a.example/x", FetchStatus.TOO_LARGE).ok
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.body = None  # type: ignore[misc]


def test_a_result_defaults_to_no_body_and_not_from_the_cache() -> None:
    result = FetchResult("https://a.example/x", FetchStatus.HOST_REFUSED)

    assert (result.body, result.final_url, result.content_type) == (None, None, None)
    assert (result.http_status, result.from_cache) == (None, False)


def test_a_tally_counts_without_changing_the_original() -> None:
    empty = HostTally("a.example")

    counted = (
        empty.with_request()
        .with_request()
        .with_outcome(FetchStatus.OK)
        .with_outcome(FetchStatus.OK)
        .with_outcome(FetchStatus.CAP_REACHED)
    )

    assert (empty.requests, dict(empty.outcomes)) == (0, {})
    assert counted.requests == 2
    assert counted.as_detail() == {"requests": 2, "outcomes": {"cap_reached": 1, "ok": 2}}
    with pytest.raises(TypeError):
        counted.outcomes[FetchStatus.OK] = 9  # type: ignore[index]


# --------------------------------------------------------------------------- indexes (8.3a)


def _ref(url: str, title: str = "Architect") -> PostingRef:
    return PostingRef(title, None, url)


def _result(status: IndexStatus, cause: str | None = None, *urls: str) -> IndexResult:
    return IndexResult("Acme", tuple(_ref(url) for url in urls), status, cause)


def test_the_index_statuses_are_the_spec_names() -> None:
    assert [status.value for status in IndexStatus] == ["ok", "empty", "unreachable", "unparseable"]


def test_a_posting_ref_and_an_index_result_are_frozen() -> None:
    ref = _ref("https://h/1")
    result = IndexResult("Acme", (ref,), IndexStatus.OK)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ref.title = "x"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.status = IndexStatus.EMPTY  # type: ignore[misc]
    assert result.cause is None


def test_postings_are_unique_by_url_in_order() -> None:
    first, again, second = _ref("https://h/1"), _ref("https://h/1", "Other"), _ref("https://h/2")

    assert unique_postings([first, again, second]) == (first, second)


@pytest.mark.parametrize(
    ("result", "degraded"),
    [
        (_result(IndexStatus.UNPARSEABLE, "invalid_xml"), True),
        (_result(IndexStatus.EMPTY, NO_POSTING_URLS), True),
        (_result(IndexStatus.EMPTY, SOURCE_EMPTY), False),
        (_result(IndexStatus.UNREACHABLE, "cap_reached"), False),
        (_result(IndexStatus.OK, None, "https://h/1"), False),
    ],
)
def test_degraded_is_a_source_that_answered_with_nothing_usable(
    result: IndexResult, degraded: bool
) -> None:
    assert result.degraded is degraded


def test_merging_keeps_every_posting_once_and_ok_when_nothing_is_wrong() -> None:
    merged = merge_index_results(
        "Acme",
        (
            _result(IndexStatus.OK, None, "https://h/1", "https://h/2"),
            _result(IndexStatus.EMPTY, SOURCE_EMPTY),
            _result(IndexStatus.OK, None, "https://h/2", "https://h/3"),
        ),
    )

    assert merged.status is IndexStatus.OK
    assert merged.cause is None
    assert [p.url for p in merged.postings] == ["https://h/1", "https://h/2", "https://h/3"]


def test_merging_carries_a_truncation() -> None:
    merged = merge_index_results(
        "Acme",
        (
            _result(IndexStatus.OK, TRUNCATED, "https://h/1"),
            _result(IndexStatus.OK, None, "https://h/2"),
        ),
    )

    assert (merged.status, merged.cause) == (IndexStatus.OK, TRUNCATED)


@pytest.mark.parametrize(
    ("worst", "others"),
    [
        (
            _result(IndexStatus.UNPARSEABLE, "wrong_shape"),
            (
                _result(IndexStatus.UNREACHABLE, "cap_reached"),
                _result(IndexStatus.OK, None, "https://h/1"),
            ),
        ),
        (
            _result(IndexStatus.UNREACHABLE, "network_error"),
            (
                _result(IndexStatus.EMPTY, NO_POSTING_URLS),
                _result(IndexStatus.OK, None, "https://h/1"),
            ),
        ),
        (
            _result(IndexStatus.EMPTY, NO_POSTING_URLS),
            (
                _result(IndexStatus.OK, TRUNCATED, "https://h/1"),
                _result(IndexStatus.EMPTY, SOURCE_EMPTY),
            ),
        ),
    ],
)
def test_merging_reports_the_worst_source_and_keeps_the_postings(
    worst: IndexResult, others: tuple[IndexResult, ...]
) -> None:
    merged = merge_index_results("Acme", (*others, worst))

    assert (merged.status, merged.cause) == (worst.status, worst.cause)
    assert [p.url for p in merged.postings] == ["https://h/1"]
    assert merged.employer == "Acme"


def test_merging_quiet_empties_is_a_quiet_empty() -> None:
    merged = merge_index_results(
        "Acme", (_result(IndexStatus.EMPTY, SOURCE_EMPTY), _result(IndexStatus.EMPTY, SOURCE_EMPTY))
    )

    assert (merged.status, merged.cause, merged.postings) == (IndexStatus.EMPTY, SOURCE_EMPTY, ())


def test_merging_nothing_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one source"):
        merge_index_results("Acme", ())


def test_merging_carries_a_named_skip_but_truncation_first() -> None:
    skipped = _result(IndexStatus.OK, NESTED_INDEX_SKIPPED, "https://h/1")
    plain = _result(IndexStatus.OK, None, "https://h/2")
    truncated = _result(IndexStatus.OK, TRUNCATED, "https://h/3")

    assert merge_index_results("Acme", (plain, skipped)).cause == NESTED_INDEX_SKIPPED
    assert merge_index_results("Acme", (skipped, truncated)).cause == TRUNCATED
