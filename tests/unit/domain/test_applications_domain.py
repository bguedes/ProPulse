"""The Application's closed status enum (story 3.2): creation only, no transition yet."""

import pytest
from pydantic import ValidationError

from propulse.domain.applications import (
    INITIAL_STATUS,
    TRANSITIONS,
    Application,
    ApplicationStatus,
    may_move,
)
from propulse.domain.ids import uuid7


def test_the_status_enum_is_closed_and_ordered_as_the_spine() -> None:
    assert [status.value for status in ApplicationStatus] == [
        "identified",
        "package_ready",
        "submitted_manually",
        "silent",
        "interview",
        "rejected",
        "offer_received",
    ]
    assert INITIAL_STATUS is ApplicationStatus.IDENTIFIED


@pytest.mark.parametrize("target", list(ApplicationStatus))
def test_no_transition_exists_yet(target: ApplicationStatus) -> None:
    assert dict(TRANSITIONS) == {}
    assert not may_move(ApplicationStatus.IDENTIFIED, target)


def test_an_unknown_status_is_refused() -> None:
    with pytest.raises(ValidationError):
        Application(id=uuid7(), offer_id=uuid7(), status="sent", created_at="2026-09-28T09:00:00Z")  # type: ignore[arg-type]
