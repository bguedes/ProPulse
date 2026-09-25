"""The Watcher's records: digest problems, remedies, the Source state and the first day read."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from propulse.domain.ids import uuid7
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer
from propulse.domain.watcher import (
    FORMAT_CHANGED_ZERO,
    KEY_SET_COMMAND,
    REMEDIES,
    STATUSES,
    ParsedDigest,
    WatcherRun,
    WatcherStatus,
    since_date,
    source_state,
    watcher_state,
)

START = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)


def _raw() -> RawOffer:
    return RawOffer(
        source=LINKEDIN_SOURCE,
        native_id="1",
        title="Architecte",
        company="Orme",
        listing_url="https://www.linkedin.com/jobs/view/1/",
        snippet="Architecte · Orme",
    )


def _run(status: WatcherStatus = "ok", started: datetime = START) -> WatcherRun:
    return WatcherRun(
        id=uuid7(),
        started_at=started,
        finished_at=started + timedelta(seconds=3),
        trigger="schedule",
        status=status,
    )


def test_a_digest_with_cards_and_none_unparsed_has_no_problem() -> None:
    digest = ParsedDigest(digest_hash="0" * 16, cards=(_raw(),))

    assert not digest.format_changed
    assert digest.problem is None


def test_a_digest_without_cards_changed_format() -> None:
    digest = ParsedDigest(digest_hash="0" * 16, cards=())

    assert digest.format_changed
    assert digest.problem == FORMAT_CHANGED_ZERO


@pytest.mark.parametrize(("unparsed", "noun"), [(1, "card"), (3, "cards")])
def test_unparsed_cards_are_counted_in_the_problem(unparsed: int, noun: str) -> None:
    digest = ParsedDigest(digest_hash="0" * 16, cards=(_raw(),), unparsed=unparsed)

    assert digest.format_changed
    assert digest.problem == f"digest format changed, {unparsed} {noun} unparsed"


def test_every_status_but_ok_has_a_remedy() -> None:
    assert set(REMEDIES) == set(STATUSES) - {"ok"}
    assert _run("ok").remedy is None
    assert KEY_SET_COMMAND in (_run("degraded_auth").remedy or "")
    assert KEY_SET_COMMAND in (_run("unconfigured").remedy or "")


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (None, "never_run"),
        ("ok", "ok"),
        ("unconfigured", "unconfigured"),
        ("degraded_unreachable", "degraded"),
        ("degraded_auth", "degraded"),
        ("format_changed", "format_changed"),
    ],
)
def test_the_source_state_follows_the_last_status(status: WatcherStatus | None, state: str) -> None:
    assert source_state(status) == state


def test_the_state_derives_from_the_last_run_and_the_last_success() -> None:
    success = _run("ok")
    latest = _run("degraded_auth", START + timedelta(hours=12))

    state = watcher_state(latest, success)

    assert state.source_state == "degraded"
    assert state.last_run == latest
    assert state.last_successful_pull == success.finished_at
    assert state.remedy == latest.remedy


def test_no_run_is_never_run() -> None:
    state = watcher_state(None, None)

    assert (state.source_state, state.last_run, state.last_successful_pull, state.remedy) == (
        "never_run",
        None,
        None,
        None,
    )


def test_the_first_run_reads_first_run_days_back() -> None:
    assert since_date(None, date(2026, 9, 24), 14) == date(2026, 9, 10)


def test_later_runs_read_from_the_day_before_the_last_success_in_utc() -> None:
    paris = timezone(timedelta(hours=2))
    success = _run("ok", datetime(2026, 9, 24, 1, 0, tzinfo=paris))  # 23:00 UTC the day before

    assert since_date(success, date(2026, 9, 30), 14) == date(2026, 9, 22)


def test_the_look_back_is_capped_at_thirty_days() -> None:
    old = _run("format_changed", datetime(2026, 6, 1, tzinfo=UTC))

    assert since_date(old, date(2026, 9, 24), 14) == date(2026, 8, 25)
    assert since_date(None, date(2026, 9, 24), 90) == date(2026, 8, 25)


@pytest.mark.parametrize(
    ("status", "state"), [("degraded_config", "degraded"), ("failed", "degraded")]
)
def test_the_new_failures_are_degraded(status: WatcherStatus, state: str) -> None:
    assert source_state(status) == state
    assert _run(status).remedy is not None


def test_the_config_remedy_names_the_settings_file() -> None:
    assert "propulse/config/watcher.toml" in (_run("degraded_config").remedy or "")


def test_the_schedule_is_shown_only_while_it_runs() -> None:
    fire = START + timedelta(hours=2)

    assert watcher_state(None, None, schedule_running=True, next_run=fire).next_run == fire
    assert watcher_state(None, None, schedule_running=False, next_run=fire).next_run is None


def test_notices_and_unauthenticated_mail_are_not_format_changes() -> None:
    for kind in ("not_digest", "unauthenticated"):
        digest = ParsedDigest(digest_hash="0" * 16, kind=kind, cards=())
        assert not digest.format_changed
        assert digest.problem is None
