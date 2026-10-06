"""Story 9.4 wiring: an auto-confirmed Offer's re-score queues its generation; the schedule's
run hands over to overnight generation; the list tags the row; nothing is frozen or marked."""

import dataclasses
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse import composition, observability
from propulse.adapters.store import (
    StoreApplicationTransitions,
    StoreJobs,
    StorePackageSnapshots,
    StorePrefills,
)
from propulse.adapters.store.applications import StoreApplications
from propulse.config.watcher import load_watcher_config
from propulse.domain.applications import ApplicationStatus
from propulse.pipeline.auto_generation import AUTO_QUEUED_EVENT
from tests.fixtures.cv.fakes import RecordingSink
from tests.integration.store.test_auto_confirm_wiring import (
    APP,
    GREEN,
    POSTING_TEXT,
    POSTING_URL,
    _resolved,
)


@pytest.fixture(autouse=True)
def _test_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from propulse.api import app as app_module

    monkeypatch.setattr(app_module, "TEST_HOSTS", ("testserver",))


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def test_a_re_score_never_queues_only_a_watcher_run_does(
    make_engine: Callable[..., Engine], tmp_path: Path, sink: RecordingSink
) -> None:
    services, sessions, _, offer = _resolved(make_engine, tmp_path)

    services.worker.run_pending()  # the auto-confirmed posting's text is scored 90

    assert StoreJobs(sessions).latest_for_offer(offer.id) is None
    assert sink.by_event(AUTO_QUEUED_EVENT) == []
    auto = services.auto
    assert auto is not None

    auto.consider()  # what the settle thread does once the run settled

    job = StoreJobs(sessions).latest_for_offer(offer.id)
    assert job is not None and job.in_flight
    assert (job.actor, job.trigger, job.force, job.scope) == ("system", "auto", False, "full")
    [entry] = sink.by_event(AUTO_QUEUED_EVENT)
    assert entry.payload["queued_ids"] == (str(offer.id),)
    assert POSTING_TEXT not in sink.dumps()


def test_a_pasted_offer_s_re_score_never_queues(
    make_engine: Callable[..., Engine], tmp_path: Path, sink: RecordingSink
) -> None:
    services, sessions, _, offer = _resolved(make_engine, tmp_path, auto_confirm=False)
    services.offers.hydrate(
        offer.id, text="Acme builds GenAI platforms. " * 20, apply_url=POSTING_URL
    )

    services.worker.run_pending()

    assert StoreJobs(sessions).latest_for_offer(offer.id) is None
    assert sink.by_event(AUTO_QUEUED_EVENT) == []


def test_whatever_the_job_s_end_nothing_is_frozen_filled_or_marked_and_the_row_says_so(
    make_engine: Callable[..., Engine], tmp_path: Path, sink: RecordingSink
) -> None:
    services, sessions, _, offer = _resolved(make_engine, tmp_path)
    services.worker.run_pending()
    assert services.auto is not None
    services.auto.consider()

    services.generator.run_pending()  # the fake model cannot adapt: the job fails

    job = StoreJobs(sessions).latest_for_offer(offer.id)
    assert job is not None and not job.in_flight and job.result != "ok"
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None and application.status is ApplicationStatus.IDENTIFIED
    assert StorePackageSnapshots(sessions).latest_for_offer(offer.id) is None
    assert StorePrefills(sessions).latest(application.id) is None
    assert StoreApplicationTransitions(sessions).submitted(application.id) is None
    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        listed = client.get("/api/offers").json()
    assert [row.get("auto_review") for row in listed["data"]] == ["generation_failed"]
    assert listed["meta"]["auto_generation"] is None
    assert StoreJobs(sessions).latest_for_offer(offer.id) == job  # reading started nothing


def test_auto_generation_off_queues_nothing(
    make_engine: Callable[..., Engine],
    tmp_path: Path,
    sink: RecordingSink,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PROPULSE_AUTO_GENERATE", "0")
    services, sessions, _, offer = _resolved(make_engine, tmp_path)
    services.worker.run_pending()
    assert services.auto is not None

    services.auto.consider()

    assert StoreJobs(sessions).latest_for_offer(offer.id) is None
    [entry] = sink.by_event(AUTO_QUEUED_EVENT)
    assert entry.payload["disabled"] == 1


class _Recorded:
    """Stands in for the APScheduler wrapper: keeps the job and the cancel it is given."""

    made: list["_Recorded"] = []  # noqa: RUF012 - the instances one test made

    def __init__(self, job: Callable[[], None], ready: object, **kwargs: Any) -> None:  # noqa: ANN401
        self.job = job
        self.cancel = kwargs["cancel"]
        _Recorded.made.append(self)

    def start(self, *, catch_up: bool = False) -> None:
        self.catch_up = catch_up

    def status(self) -> tuple[bool, None]:
        return True, None

    def stop(self) -> None:
        self.cancel()


class _Discover:
    def __init__(self, calls: list[str], *, catch_up: bool = False) -> None:
        self.calls = calls
        self.catch_up = catch_up

    def run(self, trigger: str) -> None:
        self.calls.append(f"run:{trigger}")

    def request_stop(self) -> None:
        self.calls.append("discover.stop")

    def needs_catch_up(self) -> bool:
        return self.catch_up

    def attach_schedule(self, status: object) -> None:
        del status


class _Auto:
    def __init__(self, calls: list[str]) -> None:
        self.calls = calls

    def after_run_soon(self) -> bool:
        self.calls.append("auto.after_run")
        return True

    def request_stop(self) -> None:
        self.calls.append("auto.request_stop")

    def restart(self) -> None:
        self.calls.append("auto.restart")

    def stop(self) -> None:
        self.calls.append("auto.stop")


def _wired(
    services: Any,  # noqa: ANN401 - the Services under test
    calls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    catch_up: bool = False,
    watcher: bool = True,
) -> Any:  # noqa: ANN401
    monkeypatch.setattr(composition, "WatcherScheduler", _Recorded)
    _Recorded.made = []
    return dataclasses.replace(
        services,
        discover=_Discover(calls, catch_up=catch_up) if watcher else None,
        watcher=load_watcher_config() if watcher else None,
        auto=_Auto(calls),
    )


def test_each_scheduled_run_hands_over_to_overnight_generation(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, _, _, _ = _resolved(make_engine, tmp_path)
    calls: list[str] = []
    wired = _wired(services, calls, monkeypatch)

    stop = wired.start_watcher(lambda: True)
    [scheduler] = _Recorded.made
    scheduler.job()
    stop()

    assert calls == [
        "auto.restart",
        "run:schedule",
        "auto.after_run",
        "discover.stop",
        "auto.request_stop",
        "auto.stop",
    ]


def test_the_catch_up_at_boot_hands_over_too(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, _, _, _ = _resolved(make_engine, tmp_path)
    calls: list[str] = []
    wired = _wired(services, calls, monkeypatch, catch_up=True)

    wired.start_watcher(lambda: True)
    [scheduler] = _Recorded.made
    scheduler.job()  # the catch-up firing runs the same job as a scheduled one

    assert scheduler.catch_up is True
    assert "auto.after_run" in calls


def test_without_a_watcher_overnight_generation_never_runs(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    services, _, _, _ = _resolved(make_engine, tmp_path)
    calls: list[str] = []
    wired = _wired(services, calls, monkeypatch, watcher=False)

    stop = wired.start_watcher(lambda: True)
    stop()

    assert _Recorded.made == []
    assert calls == []
