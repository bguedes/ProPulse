"""Story 9.6's pure rules: when ``Tu l'as envoyée ?`` waits, asks, comes back once, or never."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from propulse.domain.driver import (
    PROTOCOL_VERSION,
    CompanionStatus,
    DriverStatus,
    FillPlan,
    HandedOverWindow,
    WindowState,
)
from propulse.domain.prefill import PrefillOutcome
from propulse.domain.sent_question import (
    MAX_SHOWINGS,
    PRESUME_CLOSED_AFTER,
    SentEvent,
    SentRecord,
    handed_over,
    sent_question,
    window_state,
)

REF = "a1b2c3"
AT = "2026-10-06T09:00:00.000Z"
FILLED_AT = datetime(2026, 10, 6, 9, tzinfo=UTC)
SOON = FILLED_AT + timedelta(minutes=5)
LATE = FILLED_AT + PRESUME_CLOSED_AFTER + timedelta(seconds=1)


def _outcome(
    status: DriverStatus | None = DriverStatus.OK, ref: str | None = REF
) -> PrefillOutcome:
    return PrefillOutcome(
        application_id=uuid4(),
        package_version=4,
        status=status,
        handed_over=status is DriverStatus.OK,
        at=AT,
        fill_ref=ref,
    )


def _record(event: SentEvent, ref: str = REF) -> SentRecord:
    return SentRecord(fill_ref=ref, event=event, at=AT)


class Windows:
    def __init__(self, state: WindowState) -> None:
        self.state = state
        self.asked: list[str] = []

    def __call__(self, ref: str) -> WindowState:
        self.asked.append(ref)
        return self.state


def _ask(
    state: WindowState = WindowState.CLOSED,
    *,
    fill: PrefillOutcome | None = None,
    records: tuple[SentRecord, ...] = (),
    now: datetime = SOON,
    latest_version: int | None = None,
    site_checked: bool = False,
    submitted: bool = False,
) -> Any:  # noqa: ANN401 - a question or None
    return sent_question(
        _outcome() if fill is None else fill,
        submitted=submitted,
        records=records,
        window=Windows(state),
        now=now,
        latest_version=latest_version,
        site_checked=site_checked,
    )


def test_an_open_window_waits_and_a_closed_one_asks() -> None:
    waiting = sent_question(
        _outcome(), submitted=False, records=(), window=Windows(WindowState.OPEN), now=SOON
    )
    asking = sent_question(
        _outcome(), submitted=False, records=(), window=Windows(WindowState.CLOSED), now=SOON
    )

    assert waiting is not None and waiting.window is WindowState.OPEN
    assert asking is not None and asking.window is WindowState.CLOSED
    assert (asking.fill_ref, asking.package_version, asking.again) == (REF, 4, False)
    assert (asking.page_acted, asking.presumed, asking.stale) == (False, False, False)


def test_an_unknown_window_keeps_waiting_until_its_closing_is_presumed() -> None:
    waiting = _ask(WindowState.UNKNOWN, now=SOON)
    presumed = _ask(WindowState.UNKNOWN, now=LATE)

    assert waiting is not None and waiting.window is WindowState.UNKNOWN
    assert waiting.presumed is False
    assert presumed is not None and presumed.window is WindowState.CLOSED
    assert presumed.presumed is True


def test_an_open_window_is_never_presumed_closed() -> None:
    question = _ask(WindowState.OPEN, now=LATE)

    assert question is not None and question.window is WindowState.OPEN


def test_a_page_acted_fill_is_asked_about_with_its_flags() -> None:
    acted = _outcome(DriverStatus.PAGE_ACTED)
    pending = _ask(fill=acted)
    checked = _ask(fill=acted, site_checked=True)
    not_acted = _ask(site_checked=True)

    assert pending.page_acted is True and pending.site_checked is False
    assert checked.site_checked is True
    assert not_acted.site_checked is False


def test_a_newer_frozen_version_makes_the_question_stale() -> None:
    assert _ask(latest_version=5).stale is True
    assert _ask(latest_version=4).stale is False
    assert _ask(latest_version=None).stale is False


@pytest.mark.parametrize(
    "status",
    [
        None,
        DriverStatus.CAPTCHA,
        DriverStatus.DEADLINE,
        DriverStatus.FAILED,
        DriverStatus.DRIVER_BUSY,
    ],
)
def test_a_fill_that_handed_no_window_over_asks_nothing(status: DriverStatus | None) -> None:
    windows = Windows(WindowState.CLOSED)
    outcome = _outcome(status)

    assert handed_over(outcome) is False
    assert sent_question(outcome, submitted=False, records=(), window=windows, now=SOON) is None
    assert windows.asked == []


def test_nothing_is_asked_when_marked_without_a_reference_or_without_a_fill() -> None:
    windows = Windows(WindowState.CLOSED)

    for fill, submitted in ((_outcome(), True), (_outcome(ref=None), False), (None, False)):
        assert (
            sent_question(fill, submitted=submitted, records=(), window=windows, now=SOON) is None
        )
    assert windows.asked == []  # the companion is never asked then


def test_shown_once_it_comes_back_once_without_asking_the_companion_then_never() -> None:
    windows = Windows(WindowState.OPEN)
    once = (_record(SentEvent.SHOWN),)
    twice = once * MAX_SHOWINGS

    again = sent_question(_outcome(), submitted=False, records=once, window=windows, now=SOON)
    never = sent_question(_outcome(), submitted=False, records=twice, window=windows, now=SOON)

    assert again is not None and again.window is WindowState.CLOSED and again.again is True
    assert never is None
    assert windows.asked == []


def test_pas_encore_dismisses_it_for_that_fill_only() -> None:
    dismissed = (_record(SentEvent.NOT_YET, ref="older"), _record(SentEvent.NOT_YET))
    other = (_record(SentEvent.NOT_YET, ref="older"), _record(SentEvent.SHOWN, ref="older"))

    assert _ask(records=dismissed) is None
    fresh = _ask(records=other)
    assert fresh is not None and fresh.again is False


def test_the_window_state_reads_a_running_companion_of_protocol_two() -> None:
    opened = HandedOverWindow(fill_ref=REF, state=WindowState.OPEN)
    closed = HandedOverWindow(fill_ref=REF, state=WindowState.CLOSED)
    elsewhere = HandedOverWindow(fill_ref="other", state=WindowState.OPEN)

    def running(*windows: HandedOverWindow) -> CompanionStatus:
        return CompanionStatus(protocol=PROTOCOL_VERSION, handed_over=windows)

    assert window_state(running(opened), REF) is WindowState.OPEN
    assert window_state(running(opened, closed), REF) is WindowState.CLOSED
    # Running and not listing the fill: restarted since, and its stop closed the window.
    assert window_state(running(elsewhere), REF) is WindowState.CLOSED


def test_an_unreadable_or_older_companion_means_keep_waiting_never_closed() -> None:
    old = CompanionStatus(handed_over=())
    older = CompanionStatus(protocol=1)

    assert window_state(None, REF) is WindowState.UNKNOWN
    assert window_state(old, REF) is WindowState.UNKNOWN
    assert window_state(older, REF) is WindowState.UNKNOWN


def test_the_companion_reports_a_window_open_or_closed_only() -> None:
    with pytest.raises(ValidationError):
        HandedOverWindow(fill_ref=REF, state=WindowState.UNKNOWN)
    with pytest.raises(ValidationError):
        HandedOverWindow.model_validate({"fill_ref": REF, "state": "open", "host": "h"})


@pytest.mark.parametrize("ref", ["", "a" * 65, "../x", "a b", "é"])
def test_a_fill_reference_is_short_and_opaque(ref: str) -> None:
    with pytest.raises(ValidationError):
        FillPlan(url="https://jobs.lever.co/x/apply", fill_ref=ref)


def test_an_outcome_stored_before_the_story_loads_without_a_reference() -> None:
    stored = _outcome().model_dump(mode="json")
    del stored["fill_ref"]

    assert PrefillOutcome.model_validate(stored).fill_ref is None
