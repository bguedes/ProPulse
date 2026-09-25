"""The Watcher endpoints, the ``watch`` CLI's client and command, and their projection."""

import argparse
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.offer_client import OfferApiError
from propulse.api.watch_cli import EXIT_FAILED, EXIT_OK, WATCH_RUN, WATCH_STATUS, run_watch
from propulse.api.watch_client import WatchClient
from propulse.api.watcher import WATCHER_PATH, WATCHER_RUN_PATH
from propulse.domain.ids import uuid7
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.watcher import (
    KEY_SET_COMMAND,
    REMEDIES,
    WatcherRun,
    WatcherState,
    WatcherStatus,
    WatcherTrigger,
    watcher_state,
)
from propulse.pipeline.stages.discover import BUSY_MESSAGE
from propulse.ports.errors import StoreUnavailable, WatcherBusy
from tests.fixtures.cv.fakes import RecordingSink

CLI = {"X-ProPulse-Client": "cli"}
START = datetime(2026, 9, 24, 4, 0, tzinfo=UTC)


def _report(green: bool) -> GateReport:
    return GateReport(
        results=tuple(
            CheckResult(
                precondition=item,
                outcome=CheckOutcome.PASS if green else CheckOutcome.FAIL,
                resolved="ok",
                remedy=None if green else "fix it",
            )
            for item in Precondition
        )
    )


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

    def run(self, trigger: WatcherTrigger) -> WatcherRun:
        if self.error is not None:
            raise self.error
        run = _run(self.status, trigger)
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
    return TestClient(create_app(lambda: _report(green), watcher=watcher, ttl=0))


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


# --------------------------------------------------------------------------- client and command


def _watch_client(watcher: FakeWatcher) -> WatchClient:
    return WatchClient(_client(watcher))


def _args(action: str) -> argparse.Namespace:
    return argparse.Namespace(watch_command=action)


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


def test_the_default_client_targets_the_app() -> None:
    client = WatchClient()
    try:
        assert str(client._client.base_url) == "http://127.0.0.1:8000"  # noqa: SLF001
    finally:
        client.close()
