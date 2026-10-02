"""Story 8.2: a read's named status and a host's tally are plain, frozen values."""

import dataclasses

import pytest

from propulse.domain.careers import FetchResult, FetchStatus, HostTally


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
