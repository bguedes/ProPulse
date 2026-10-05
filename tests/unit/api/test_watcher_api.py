"""The Watcher endpoints, the ``watch`` CLI's client and command, and their projection."""

import argparse
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.offer_client import OfferApiError
from propulse.api.watch_cli import (
    EXIT_FAILED,
    EXIT_OK,
    WATCH_RUN,
    WATCH_STATUS,
    add_watch_parser,
    run_watch,
)
from propulse.api.watch_client import WatchClient
from propulse.api.watcher import (
    SINCE_MALFORMED,
    SINCE_REPEATED,
    WATCHER_PATH,
    WATCHER_RUN_PATH,
)
from propulse.domain.careers import DegradedSource, HealthSource
from propulse.domain.ids import uuid7
from propulse.domain.watcher import (
    KEY_SET_COMMAND,
    MAX_LOOKBACK_DAYS,
    REMEDIES,
    SINCE_OUT_OF_RANGE,
    DigestProblem,
    MailboxFetch,
    RunSnapshot,
    WatcherRun,
    WatcherState,
    WatcherStatus,
    WatcherTrigger,
    careers_degraded,
    watcher_state,
)
from propulse.observability.projection import careers_line
from propulse.pipeline.stages.discover import (
    BUSY_MESSAGE,
    HEALTH_READ_FAILED_EVENT,
    DiscoverStage,
)
from propulse.ports.errors import StoreUnavailable, WatcherBusy, WatcherSinceInvalid
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.unit.api.support import report_green

CLI = {"X-ProPulse-Client": "cli"}
START = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)


def _run(status: WatcherStatus = "ok", trigger: WatcherTrigger = "manual") -> WatcherRun:
    return WatcherRun(
        id=uuid7(),
        started_at=START,
        finished_at=START + timedelta(seconds=4),
        trigger=trigger,
        status=status,
        messages=2,
        cards=12,
        created=10,
        duplicates=2,
        unparsed=0,
        error_kind=None if status == "ok" else "MailboxAuthFailed",
    )


class FakeWatcher:
    """Answers fixed runs; raises ``error`` when one is set."""

    def __init__(self, status: WatcherStatus = "ok", error: Exception | None = None) -> None:
        self.status = status
        self.error = error
        self.runs: list[WatcherRun] = []
        self.schedule: tuple[bool, datetime | None] = (False, None)
        self.since: list[date | None] = []
        self.offending: tuple[DigestProblem, ...] = ()

    def run(self, trigger: WatcherTrigger, since: date | None = None) -> WatcherRun:
        self.since.append(since)
        if self.error is not None:
            raise self.error
        run = _run(self.status, trigger).model_copy(update={"offending_digests": self.offending})
        self.runs.append(run)
        return run

    def state(self) -> WatcherState:
        if self.error is not None:
            raise self.error
        latest = self.runs[-1] if self.runs else None
        success = next((run for run in reversed(self.runs) if run.status == "ok"), None)
        return watcher_state(
            latest, success, schedule_running=self.schedule[0], next_run=self.schedule[1]
        )


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _client(watcher: FakeWatcher, *, green: bool = True) -> TestClient:
    return TestClient(create_app(lambda: report_green(green), watcher=watcher, ttl=0))


def test_a_manual_run_answers_the_run_row() -> None:
    watcher = FakeWatcher()

    response = _client(watcher).post(WATCHER_RUN_PATH, headers=CLI)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["trigger"] == "manual"
    assert (data["status"], data["created"], data["duplicates"], data["remedy"]) == (
        "ok",
        10,
        2,
        None,
    )
    assert len(watcher.runs) == 1


def test_a_degraded_run_is_a_run_with_its_remedy() -> None:
    response = _client(FakeWatcher("degraded_auth")).post(WATCHER_RUN_PATH, headers=CLI)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "degraded_auth"
    assert KEY_SET_COMMAND in data["remedy"]


def test_a_run_requires_the_cli_header() -> None:
    watcher = FakeWatcher()

    response = _client(watcher).post(WATCHER_RUN_PATH)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert watcher.runs == []


def test_the_routes_sit_behind_the_gate() -> None:
    watcher = FakeWatcher()
    client = _client(watcher, green=False)

    assert client.post(WATCHER_RUN_PATH, headers=CLI).status_code == 503
    assert client.get(WATCHER_PATH).status_code == 503
    assert watcher.runs == []


def test_the_state_names_the_source_state_the_last_run_and_the_last_pull() -> None:
    watcher = FakeWatcher()
    client = _client(watcher)
    assert client.get(WATCHER_PATH).json()["data"] == {
        "source_state": "never_run",
        "last_run": None,
        "last_successful_pull": None,
        "remedy": None,
        "schedule_running": False,
        "next_run": None,
        "careers_degraded": [],
    }

    client.post(WATCHER_RUN_PATH, headers=CLI)
    data = client.get(WATCHER_PATH).json()["data"]

    assert data["source_state"] == "ok"
    assert data["last_run"]["remedy"] is None
    assert data["last_successful_pull"] == "2026-09-24T04:00:04Z"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (StoreUnavailable("the store failed"), "store_unavailable"),
        (RuntimeError("x"), "watcher_failed"),
    ],
)
def test_a_failure_is_an_envelope_that_leaks_nothing(error: Exception, code: str) -> None:
    client = _client(FakeWatcher(error=error))

    for response in (client.post(WATCHER_RUN_PATH, headers=CLI), client.get(WATCHER_PATH)):
        assert response.status_code == 500
        body = response.json()
        assert body["ok"] is False
        assert body["error"]["code"] == code
        assert str(error) not in body["error"]["message"]


@pytest.mark.parametrize(
    "error",
    [
        WatcherBusy(BUSY_MESSAGE),
        StoreUnavailable("the store failed"),
        WatcherSinceInvalid(SINCE_OUT_OF_RANGE),
    ],
)
def test_a_known_refusal_is_not_recorded_as_a_failed_request(
    error: Exception, sink: RecordingSink
) -> None:
    response = _client(FakeWatcher(error=error)).post(WATCHER_RUN_PATH, headers=CLI)

    assert response.json()["ok"] is False
    assert sink.by_event("api.request_failed") == []


# --------------------------------------------------------------------------- client and command


def _watch_client(watcher: FakeWatcher) -> WatchClient:
    return WatchClient(_client(watcher))


def _args(action: str, since: date | None = None) -> argparse.Namespace:
    return argparse.Namespace(watch_command=action, since=since)


def test_the_client_reads_a_run_and_its_remedy() -> None:
    report = _watch_client(FakeWatcher("format_changed")).run()

    assert report.run.status == "format_changed"
    assert report.remedy is not None


def test_the_client_reads_the_state() -> None:
    watcher = FakeWatcher()
    watcher.run("schedule")

    state = _watch_client(watcher).state()

    assert state.source_state == "ok"
    assert state.last_run is not None
    assert state.last_run.trigger == "schedule"


def test_watch_run_prints_the_counts_and_exits_0_when_ok(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = run_watch(_args(WATCH_RUN), lambda: _watch_client(FakeWatcher()))

    assert code == EXIT_OK
    assert capsys.readouterr().out == (
        "watcher run ok (manual): 2 messages, 12 cards, 10 created, 2 duplicates, 0 unparsed, "
        "0 ignored\n"
    )


def test_watch_run_prints_the_remedy_and_exits_1_when_degraded(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = run_watch(_args(WATCH_RUN), lambda: _watch_client(FakeWatcher("degraded_auth")))

    assert code == EXIT_FAILED
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("watcher run degraded_auth (manual): ")
    assert out[1].startswith("remedy: ") and KEY_SET_COMMAND in out[1]


def test_watch_run_exits_0_when_unconfigured(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_watch(_args(WATCH_RUN), lambda: _watch_client(FakeWatcher("unconfigured"))) == 0
    assert "remedy: " in capsys.readouterr().out


def test_watch_status_prints_the_state(capsys: pytest.CaptureFixture[str]) -> None:
    watcher = FakeWatcher("degraded_unreachable")
    watcher.run("schedule")
    watcher.schedule = (True, datetime(2026, 9, 24, 16, 0, tzinfo=UTC))

    code = run_watch(_args(WATCH_STATUS), lambda: _watch_client(watcher))

    assert code == EXIT_OK
    assert capsys.readouterr().out.splitlines() == [
        "source: degraded",
        "last run: 2026-09-24T04:00:00.000Z schedule degraded_unreachable: 2 messages, "
        "12 cards, 10 created, 2 duplicates, 0 unparsed, 0 ignored",
        "last successful pull: never",
        "schedule: running, next run 2026-09-24T16:00:00.000Z",
        "remedy: the mailbox could not be reached: check the network; the next run tries again",
    ]


def test_watch_status_before_any_run(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_watch(_args(WATCH_STATUS), lambda: _watch_client(FakeWatcher())) == EXIT_OK
    assert capsys.readouterr().out.splitlines() == [
        "source: never_run",
        "last run: never",
        "last successful pull: never",
        "schedule: not running",
    ]


def test_a_manual_run_during_a_run_is_refused_with_409() -> None:
    response = _client(FakeWatcher(error=WatcherBusy(BUSY_MESSAGE))).post(
        WATCHER_RUN_PATH, headers=CLI
    )

    assert response.status_code == 409
    assert response.json()["error"] == {"code": "watcher_busy", "message": BUSY_MESSAGE}


def test_watch_run_names_a_busy_watcher_and_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    watcher = FakeWatcher(error=WatcherBusy(BUSY_MESSAGE))

    assert run_watch(_args(WATCH_RUN), lambda: _watch_client(watcher)) == EXIT_FAILED
    assert capsys.readouterr().err == ("watcher_busy: a run is in progress; retry in a minute\n")


def test_an_unexpected_failure_is_recorded_before_the_500(sink: RecordingSink) -> None:
    response = _client(FakeWatcher(error=RuntimeError("secret detail"))).get(WATCHER_PATH)

    assert response.status_code == 500
    [event] = sink.by_event("api.request_failed")
    assert (event.level, event.status) == ("error", "watcher_failed")
    assert event.payload == {"error_type": "RuntimeError"}
    assert "secret detail" not in sink.dumps()


@pytest.mark.parametrize(
    "status", ["format_changed", "degraded_unreachable", "degraded_config", "failed"]
)
def test_watch_run_exits_1_with_the_remedy_for_a_run_that_is_not_ok(
    status: WatcherStatus, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run_watch(_args(WATCH_RUN), lambda: _watch_client(FakeWatcher(status)))

    assert code == EXIT_FAILED
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"watcher run {status} (manual): ")
    assert out[1] == f"remedy: {REMEDIES[status]}"


def test_a_refusal_is_named_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    watcher = FakeWatcher(error=StoreUnavailable("x"))

    assert run_watch(_args(WATCH_RUN), lambda: _watch_client(watcher)) == EXIT_FAILED
    assert capsys.readouterr().err.startswith("store_unavailable: ")


def _transport_client(handler: httpx.MockTransport) -> WatchClient:
    return WatchClient(httpx.Client(transport=handler, base_url="http://app.test"))


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=["not", "an", "envelope"]),
        httpx.Response(200, json={"ok": True, "data": "text"}),
        httpx.Response(200, json={"ok": True, "data": {"status": "ok"}}),
        httpx.Response(200, json={"ok": True, "data": {"remedy": 3}}),
        httpx.Response(500, json={"ok": False, "error": "text"}),
    ],
)
def test_the_client_refuses_what_is_not_a_valid_run(answer: httpx.Response) -> None:
    client = _transport_client(httpx.MockTransport(lambda request: answer))

    with pytest.raises(OfferApiError) as raised:
        client.run()
    assert raised.value.code == "bad_response"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"ok": True, "data": None}),
        httpx.Response(200, json={"ok": True, "data": {"source_state": "lost"}}),
    ],
)
def test_the_client_refuses_what_is_not_a_valid_state(answer: httpx.Response) -> None:
    client = _transport_client(httpx.MockTransport(lambda request: answer))

    with pytest.raises(OfferApiError, match="bad_response"):
        client.state()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError("refused"), "app_unreachable"),
        (httpx.ReadTimeout("slow"), "app_timeout"),
    ],
)
def test_an_unreachable_app_is_named(error: Exception, code: str) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(OfferApiError) as raised:
        _transport_client(httpx.MockTransport(fail)).state()
    assert raised.value.code == code


def test_a_timed_out_run_says_it_may_still_be_going_and_to_check_the_status() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(OfferApiError) as raised:
        _transport_client(httpx.MockTransport(slow)).run()

    assert "may still be going" in raised.value.message
    assert "watch status" in raised.value.message
    assert "retry" not in raised.value.message


def test_the_default_client_targets_the_app() -> None:
    client = WatchClient()
    try:
        assert str(client._client.base_url) == "http://127.0.0.1:8000"  # noqa: SLF001
    finally:
        client.close()


# ------------------------------------------------ offending digests and the --since window (2.3a)

OFFENDING = (
    DigestProblem(sent_at=datetime(2026, 9, 24, 13, 38, 27, tzinfo=UTC), cards=4, unparsed=2),
    DigestProblem(sent_at=None, cards=0, unparsed=1),
)
LABELS = [
    "format_changed digest 2026-09-24T13:38:27Z: 4 cards, 2 unparsed",
    "format_changed digest unknown date: 0 cards, 1 unparsed",
]


def test_since_reaches_the_service() -> None:
    watcher = FakeWatcher()

    response = _client(watcher).post(f"{WATCHER_RUN_PATH}?since=2026-09-11", headers=CLI)

    assert response.status_code == 200
    assert watcher.since == [date(2026, 9, 11)]


@pytest.mark.parametrize("value", ["11/09/2026", "20260911", "2026-02-30", "", "2026-9-11"])
def test_a_malformed_since_is_invalid_input_and_nothing_runs(value: str) -> None:
    watcher = FakeWatcher()

    response = _client(watcher).post(WATCHER_RUN_PATH, params={"since": value}, headers=CLI)

    assert response.status_code == 422
    assert response.json()["error"] == {"code": "invalid_input", "message": SINCE_MALFORMED}
    assert watcher.since == []


def test_a_repeated_since_is_invalid_input_and_nothing_runs() -> None:
    watcher = FakeWatcher()

    response = _client(watcher).post(
        f"{WATCHER_RUN_PATH}?since=2026-09-11&since=2026-09-12", headers=CLI
    )

    assert response.status_code == 422
    assert response.json()["error"] == {"code": "invalid_input", "message": SINCE_REPEATED}
    assert watcher.since == []


def test_a_since_out_of_range_is_invalid_input() -> None:
    watcher = FakeWatcher(error=WatcherSinceInvalid(SINCE_OUT_OF_RANGE))

    response = _client(watcher).post(f"{WATCHER_RUN_PATH}?since=2026-01-01", headers=CLI)

    assert response.status_code == 422
    assert response.json()["error"] == {"code": "invalid_input", "message": SINCE_OUT_OF_RANGE}


class _NoMailbox:
    def is_configured(self) -> bool:
        return True

    def fetch(self, since: date) -> MailboxFetch:
        raise AssertionError("an out-of-range since must never reach the mailbox")


class _NoRuns:
    def record(self, run: WatcherRun) -> None:
        raise AssertionError("an out-of-range since must record no run")

    def snapshot(self) -> RunSnapshot:
        return RunSnapshot(None, None, None)

    def last_fetched(self) -> WatcherRun | None:
        return None


@pytest.mark.parametrize("since", ["2026-08-24", "2026-09-25"])
def test_a_since_out_of_range_is_refused_by_the_real_stage(since: str) -> None:
    stage = DiscoverStage(
        _NoMailbox(),
        lambda raw: None,
        MemoryOffers(),
        _NoRuns(),
        first_run_days=14,
        clock=lambda: START,
        timezone=ZoneInfo("Europe/Paris"),
    )
    client = TestClient(create_app(lambda: report_green(True), watcher=stage, ttl=0))

    response = client.post(WATCHER_RUN_PATH, params={"since": since}, headers=CLI)

    assert response.status_code == 422
    assert response.json()["error"] == {"code": "invalid_input", "message": SINCE_OUT_OF_RANGE}


def test_a_run_answers_its_offending_digests_with_utc_dates() -> None:
    watcher = FakeWatcher("format_changed")
    watcher.offending = OFFENDING

    data = _client(watcher).post(WATCHER_RUN_PATH, headers=CLI).json()["data"]

    assert data["offending_digests"] == [
        {"sent_at": "2026-09-24T13:38:27Z", "cards": 4, "unparsed": 2},
        {"sent_at": None, "cards": 0, "unparsed": 1},
    ]


def test_watch_run_passes_since_and_names_a_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    watcher = FakeWatcher(error=WatcherSinceInvalid(SINCE_OUT_OF_RANGE))

    code = run_watch(_args(WATCH_RUN, date(2026, 1, 1)), lambda: _watch_client(watcher))

    assert code == EXIT_FAILED
    assert watcher.since == [date(2026, 1, 1)]
    assert capsys.readouterr().err == f"invalid_input: {SINCE_OUT_OF_RANGE}\n"


def test_watch_run_lists_each_offending_digest_by_date(
    capsys: pytest.CaptureFixture[str],
) -> None:
    watcher = FakeWatcher("format_changed")
    watcher.offending = OFFENDING

    code = run_watch(_args(WATCH_RUN), lambda: _watch_client(watcher))

    assert code == EXIT_FAILED
    out = capsys.readouterr().out.splitlines()
    assert out[1:3] == LABELS
    assert out[3] == f"remedy: {REMEDIES['format_changed']}"


def test_watch_status_lists_the_last_run_s_offending_digests(
    capsys: pytest.CaptureFixture[str],
) -> None:
    watcher = FakeWatcher("format_changed")
    watcher.offending = OFFENDING
    watcher.run("schedule")

    assert run_watch(_args(WATCH_STATUS), lambda: _watch_client(watcher)) == EXIT_OK
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("last run: 2026-09-24T04:00:00.000Z schedule format_changed: ")
    assert out[2:4] == LABELS
    assert out[4] == "last successful pull: never"


def test_the_watch_parser_reads_since() -> None:
    parser = argparse.ArgumentParser()
    add_watch_parser(parser.add_subparsers(dest="command"))

    assert parser.parse_args(["watch", "run", "--since", "2026-09-11"]).since == date(2026, 9, 11)
    assert parser.parse_args(["watch", "run"]).since is None
    with pytest.raises(SystemExit):
        parser.parse_args(["watch", "run", "--since", "11/09/2026"])


def test_the_since_help_names_the_look_back_limit(capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    add_watch_parser(parser.add_subparsers(dest="command"))

    with pytest.raises(SystemExit):
        parser.parse_args(["watch", "run", "--help"])
    assert f"{MAX_LOOKBACK_DAYS} days back" in " ".join(capsys.readouterr().out.split())


# --------------------------------------------------------------------------- careers health (8.5)

DEGRADED = (
    DegradedSource("Accenture", HealthSource.CXS, "no_parsed_postings", "2026-10-03T07:01:00.000Z"),
    DegradedSource("Thales", HealthSource.SITEMAP, "no_posting_urls", "2026-10-02T05:00:00.000Z"),
)


def _stage_with_degraded() -> DiscoverStage:
    return DiscoverStage(
        _NoMailbox(),
        lambda raw: None,
        MemoryOffers(),
        _NoRuns(),
        first_run_days=14,
        clock=lambda: START,
        careers_degraded=lambda: DEGRADED,
    )


def test_the_state_lists_the_degraded_careers_sources() -> None:
    client = TestClient(create_app(lambda: report_green(True), watcher=_stage_with_degraded()))

    data = client.get(WATCHER_PATH).json()["data"]

    assert data["careers_degraded"] == [
        {
            "employer": "Accenture",
            "source": "cxs",
            "cause": "no_parsed_postings",
            "since": "2026-10-03T07:01:00Z",
        },
        {
            "employer": "Thales",
            "source": "sitemap",
            "cause": "no_posting_urls",
            "since": "2026-10-02T05:00:00Z",
        },
    ]


def test_watch_status_prints_each_degraded_careers_site(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = TestClient(create_app(lambda: report_green(True), watcher=_stage_with_degraded()))

    assert run_watch(_args(WATCH_STATUS), lambda: WatchClient(client)) == EXIT_OK

    assert capsys.readouterr().out.splitlines()[-2:] == [
        "careers site changed: Accenture, Workday search (postings listed, none readable) since "
        "2026-10-03: offers still resolve through the sitemap, with fewer postings",
        "careers site changed: Thales, sitemap (no posting links found) since 2026-10-02: its "
        "offers need a paste until the reader is fixed",
    ]


def test_a_stage_without_careers_health_lists_none() -> None:
    stage = DiscoverStage(
        _NoMailbox(), lambda raw: None, MemoryOffers(), _NoRuns(), first_run_days=1
    )

    assert stage.state().careers_degraded == ()


def test_a_failed_read_of_the_careers_health_reports_none_and_is_emitted(
    sink: RecordingSink,
) -> None:
    def failing() -> tuple[DegradedSource, ...]:
        raise StoreUnavailable("the store failed")

    stage = DiscoverStage(
        _NoMailbox(),
        lambda raw: None,
        MemoryOffers(),
        _NoRuns(),
        first_run_days=1,
        careers_degraded=failing,
    )

    assert stage.state().careers_degraded == ()
    [entry] = sink.by_event(HEALTH_READ_FAILED_EVENT)
    assert entry.level == "error"
    assert "the store failed" not in sink.dumps()


def test_an_unknown_cause_reads_as_an_unexpected_answer() -> None:
    entry = careers_degraded(
        (DegradedSource("BCG", HealthSource.BOARD, "brand_new", "2026-10-02T23:30:00.000Z"),)
    )[0]

    assert careers_line(entry) == (
        "careers site changed: BCG, job board API (an unexpected answer) since 2026-10-02: its "
        "offers need a paste until the reader is fixed"
    )


@pytest.mark.parametrize(
    ("cause", "words"),
    [
        ("no_sitemap_in_robots", "no sitemap listed in its robots.txt"),
        ("robots_unavailable", "its robots.txt could not be read"),
        ("robots_crawl_delay_too_long", "its robots.txt asks for too long a crawl delay"),
    ],
)
def test_the_causes_of_an_entry_declared_from_a_pasted_url_are_named(
    cause: str, words: str
) -> None:
    entry = careers_degraded(
        (DegradedSource("TotalEnergies", HealthSource.SITEMAP, cause, "2026-10-05T09:00:00.000Z"),)
    )[0]

    assert careers_line(entry) == (
        f"careers site changed: TotalEnergies, sitemap ({words}) since 2026-10-05: its offers "
        "need a paste until the reader is fixed"
    )
