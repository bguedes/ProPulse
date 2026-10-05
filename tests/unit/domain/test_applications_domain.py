"""The Application's closed status enum (story 3.2) and its one named action (story 3.11)."""

import pytest
from pydantic import ValidationError

from propulse.domain.applications import (
    INITIAL_STATUS,
    TRANSITIONS,
    Application,
    ApplicationAction,
    ApplicationStatus,
    ApplicationTransition,
    IllegalTransition,
    may_move,
    transition,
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


MARKABLE = {ApplicationStatus.IDENTIFIED, ApplicationStatus.PACKAGE_READY}
EXPECTED_MESSAGES = {
    ApplicationStatus.SUBMITTED_MANUALLY: "it is already marked as submitted",
    ApplicationStatus.SILENT: "it is silent",
    ApplicationStatus.INTERVIEW: "it is interview",
    ApplicationStatus.REJECTED: "it is rejected",
    ApplicationStatus.OFFER_RECEIVED: "it is offer received",
}


def _in(status: ApplicationStatus) -> Application:
    return Application(
        id=uuid7(), offer_id=uuid7(), status=status, created_at="2026-09-30T09:00:00Z"
    )


def test_the_table_holds_mark_submitted_and_posting_rejected() -> None:
    assert list(ApplicationAction) == [
        ApplicationAction.MARK_SUBMITTED,
        ApplicationAction.POSTING_REJECTED,
    ]
    assert set(TRANSITIONS) == set(ApplicationAction)
    rule = TRANSITIONS[ApplicationAction.MARK_SUBMITTED]
    assert rule.sources == MARKABLE
    assert rule.target is ApplicationStatus.SUBMITTED_MANUALLY
    back = TRANSITIONS[ApplicationAction.POSTING_REJECTED]  # story 9.3
    assert back.sources == MARKABLE
    assert back.target is ApplicationStatus.IDENTIFIED


@pytest.mark.parametrize("status", sorted(MARKABLE))
def test_mark_submitted_moves_a_markable_application(status: ApplicationStatus) -> None:
    application = _in(status)

    moved = transition(application, ApplicationAction.MARK_SUBMITTED)

    assert moved is ApplicationStatus.SUBMITTED_MANUALLY
    assert application.status is status  # pure: the Application is not changed


@pytest.mark.parametrize("status", [s for s in ApplicationStatus if s not in MARKABLE])
def test_mark_submitted_is_illegal_from_any_other_status(status: ApplicationStatus) -> None:
    with pytest.raises(IllegalTransition) as raised:
        transition(_in(status), ApplicationAction.MARK_SUBMITTED)

    assert raised.value.current is status
    assert raised.value.action is ApplicationAction.MARK_SUBMITTED
    assert str(raised.value) == EXPECTED_MESSAGES[status]


@pytest.mark.parametrize("current", list(ApplicationStatus))
@pytest.mark.parametrize("target", list(ApplicationStatus))
def test_may_move_follows_the_table(current: ApplicationStatus, target: ApplicationStatus) -> None:
    expected = current in MARKABLE and target in {
        ApplicationStatus.SUBMITTED_MANUALLY,
        ApplicationStatus.IDENTIFIED,  # posting_rejected (story 9.3)
    }
    assert may_move(current, target) is expected


def test_a_transition_names_a_version_from_one() -> None:
    fields = {
        "application_id": uuid7(),
        "action": "mark_submitted",
        "from_status": "identified",
        "to_status": "submitted_manually",
        "at": "2026-09-30T09:00:00Z",
    }
    assert ApplicationTransition(**fields, package_version=2).package_version == 2  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ApplicationTransition(**fields, package_version=0)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ApplicationTransition(**{**fields, "action": "set_status"}, package_version=1)  # type: ignore[arg-type]


def test_an_unknown_status_is_refused() -> None:
    with pytest.raises(ValidationError):
        Application(id=uuid7(), offer_id=uuid7(), status="sent", created_at="2026-09-28T09:00:00Z")  # type: ignore[arg-type]
