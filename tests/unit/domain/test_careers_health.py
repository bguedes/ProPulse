"""Story 8.5: what an index or a posting read says about its careers source's health."""

import pytest

from propulse.domain.careers import (
    INVALID_XML,
    NO_PARSED_POSTINGS,
    NO_POSTING_URLS,
    POSTING_UNPARSEABLE,
    SOURCE_EMPTY,
    TRUNCATED,
    WRONG_SHAPE,
    DegradedSource,
    HealthSource,
    HealthStatus,
    IndexResult,
    IndexStatus,
    PostingRef,
    detail_health,
    health_of,
    in_registry,
)
from propulse.domain.postings import NO_JOB_POSTING, POSTING_NOT_LISTED, ReadStatus

POSTING = PostingRef("Architecte IA", None, "https://careers.example.com/job/1/a")


@pytest.mark.parametrize(
    ("status", "cause", "expected"),
    [
        (IndexStatus.OK, None, (HealthStatus.OK, None)),
        (IndexStatus.OK, TRUNCATED, (HealthStatus.OK, None)),
        (IndexStatus.EMPTY, SOURCE_EMPTY, (HealthStatus.OK, None)),
        (IndexStatus.EMPTY, NO_POSTING_URLS, (HealthStatus.DEGRADED, NO_POSTING_URLS)),
        (IndexStatus.UNPARSEABLE, WRONG_SHAPE, (HealthStatus.DEGRADED, WRONG_SHAPE)),
        (IndexStatus.UNPARSEABLE, NO_PARSED_POSTINGS, (HealthStatus.DEGRADED, NO_PARSED_POSTINGS)),
        (IndexStatus.UNPARSEABLE, INVALID_XML, (HealthStatus.DEGRADED, INVALID_XML)),
        (IndexStatus.UNPARSEABLE, None, (HealthStatus.DEGRADED, WRONG_SHAPE)),
        (IndexStatus.UNREACHABLE, "network_error", None),
        (IndexStatus.UNREACHABLE, "robots_disallowed", None),
    ],
)
def test_health_of_an_index(
    status: IndexStatus, cause: str | None, expected: tuple[HealthStatus, str | None] | None
) -> None:
    postings = (POSTING,) if status is IndexStatus.OK else ()

    assert health_of(IndexResult("Thales", postings, status, cause)) == expected


@pytest.mark.parametrize(
    ("status", "cause", "expected"),
    [
        (ReadStatus.OK, None, (HealthStatus.OK, None)),
        (ReadStatus.UNPARSEABLE, NO_JOB_POSTING, (HealthStatus.DEGRADED, POSTING_UNPARSEABLE)),
        (ReadStatus.UNPARSEABLE, POSTING_NOT_LISTED, None),  # withdrawn, not broken
        (ReadStatus.EMPTY_DESCRIPTION, None, None),
        (ReadStatus.UNREACHABLE, "network_error", None),
    ],
)
def test_health_of_a_posting_read(
    status: ReadStatus, cause: str | None, expected: tuple[HealthStatus, str | None] | None
) -> None:
    assert detail_health(status, cause) == expected


def test_only_registry_employers_are_reported() -> None:
    kept = DegradedSource("Thales", HealthSource.SITEMAP, NO_POSTING_URLS, "2026-10-03T07:00:00Z")
    gone = DegradedSource("Atos", HealthSource.SITEMAP, NO_POSTING_URLS, "2026-10-03T07:00:00Z")

    assert in_registry([gone, kept], ("Thales", "BCG")) == [kept]
