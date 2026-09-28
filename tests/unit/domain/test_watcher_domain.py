"""The Watcher's records: digest problems, remedies, the Source state and the first day read."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from propulse.domain.ids import uuid7
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer
from propulse.domain.watcher import (
    FORMAT_CHANGED_ZERO,
    KEY_SET_COMMAND,
    MAX_LOOKBACK_DAYS,
    REMEDIES,
    STATUSES,
    DigestProblem,
    ParsedDigest,
    WatcherRun,
    WatcherStatus,
    check_since,
    date_header_utc,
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


@pytest.mark.parametrize("before", ["ok", "degraded_auth", None])
def test_an_interrupted_run_is_never_degraded_and_keeps_the_state_before_it(
    before: WatcherStatus | None,
) -> None:
    settled = None if before is None else _run(before)
    interrupted = _run("interrupted", START + timedelta(hours=12))

    state = watcher_state(interrupted, None, last_settled=settled)

    expected = {"ok": "ok", "degraded_auth": "degraded", None: "never_run"}[before]
    assert state.source_state == expected
    assert state.last_run == interrupted
    assert state.remedy is not None and "next run reads the same days" in state.remedy
    assert source_state("interrupted") != "degraded"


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


# ------------------------------------------------ offending digests and the --since window (2.3a)


@pytest.mark.parametrize(
    ("problem", "label"),
    [
        (
            DigestProblem(
                sent_at=datetime(2026, 9, 24, 15, 38, 27, tzinfo=timezone(timedelta(hours=2))),
                cards=4,
                unparsed=2,
            ),
            "format_changed digest 2026-09-24T13:38:27Z: 4 cards, 2 unparsed",
        ),
        (
            DigestProblem(sent_at=datetime(2026, 9, 24, 4, tzinfo=UTC), cards=0, unparsed=0),
            "format_changed digest 2026-09-24T04:00:00Z: 0 cards, 0 unparsed",
        ),
        (
            DigestProblem(sent_at=None, cards=0, unparsed=1),
            "format_changed digest unknown date: 0 cards, 1 unparsed",
        ),
    ],
)
def test_a_digest_problem_is_named_by_its_date_and_counts(
    problem: DigestProblem, label: str
) -> None:
    assert problem.label == label


def test_a_run_names_no_digest_by_default() -> None:
    assert _run().offending_digests == ()


@pytest.mark.parametrize("days_back", [0, 1, MAX_LOOKBACK_DAYS])
def test_since_within_the_look_back_is_accepted(days_back: int) -> None:
    today = date(2026, 9, 25)
    since = today - timedelta(days=days_back)

    assert check_since(since, today) == since


@pytest.mark.parametrize("since", [date(2026, 9, 26), date(2026, 8, 25)])
def test_since_in_the_future_or_beyond_the_look_back_is_refused(since: date) -> None:
    with pytest.raises(ValueError, match="within the last 30 days"):
        check_since(since, date(2026, 9, 25))


def test_a_digest_problem_refuses_a_naive_date() -> None:
    with pytest.raises(ValidationError):
        DigestProblem(sent_at=datetime(2026, 9, 24, 13, 38, 27), cards=0, unparsed=1)  # noqa: DTZ001


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("not a date", None),
        ("Thu, 24 Sep 2026 15:38:27 +0200", datetime(2026, 9, 24, 13, 38, 27, tzinfo=UTC)),
        ("Thu, 24 Sep 2026 13:38:27 -0000", datetime(2026, 9, 24, 13, 38, 27, tzinfo=UTC)),
        ("Fri, 31 Dec 9999 23:59:59 -2359", None),
        ("Thu, 24 Sep 99999 10:00:00 +0000", None),
    ],
)
def test_a_date_header_is_read_in_utc_or_not_at_all(
    header: str | None, expected: datetime | None
) -> None:
    assert date_header_utc(header) == expected
