"""The Watcher's schedule: 06:00 and 18:00 Europe/Paris, no overlap, no run on a red gate."""

import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from propulse import observability
from propulse.adapters.scheduler import (
    CATCH_UP_JOB_ID,
    FAILED_EVENT,
    JOB_ID,
    SKIPPED_EVENT,
    WatcherScheduler,
    build_trigger,
    next_fire_time,
)
from tests.fixtures.cv.fakes import RecordingSink

PARIS = ZoneInfo("Europe/Paris")
TIMES = ("06:00", "18:00")


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 9, 24, 3, 0, tzinfo=PARIS), datetime(2026, 9, 24, 6, 0, tzinfo=PARIS)),
        (datetime(2026, 9, 24, 6, 0, 1, tzinfo=PARIS), datetime(2026, 9, 24, 18, 0, tzinfo=PARIS)),
        (datetime(2026, 9, 24, 19, 0, tzinfo=PARIS), datetime(2026, 9, 25, 6, 0, tzinfo=PARIS)),
        # the clocks go back on 25 October 2026: 06:00 is then UTC+1, not UTC+2
        (datetime(2026, 10, 24, 20, 0, tzinfo=PARIS), datetime(2026, 10, 25, 6, 0, tzinfo=PARIS)),
    ],
)
def test_the_trigger_fires_at_six_and_eighteen_paris_time(
    now: datetime, expected: datetime
) -> None:
    fired = next_fire_time(build_trigger(TIMES, "Europe/Paris"), now)

    assert fired is not None
    assert fired == expected
    assert fired.astimezone(PARIS).strftime("%H:%M") in TIMES


def test_the_trigger_follows_the_utc_offset_of_the_season() -> None:
    trigger = build_trigger(("06:00",), "Europe/Paris")

    summer = next_fire_time(trigger, datetime(2026, 7, 1, tzinfo=UTC))
    winter = next_fire_time(trigger, datetime(2026, 12, 1, tzinfo=UTC))

    assert summer is not None and winter is not None
    assert summer.astimezone(UTC).hour == 4
    assert winter.astimezone(UTC).hour == 5


class FakeScheduler:
    """Records what the Watcher asks of APScheduler."""

    def __init__(self) -> None:
        self.config: dict[str, Any] = {}
        self.jobs: list[tuple[Any, Any, dict[str, Any]]] = []
        self.started = False
        self.shutdown_wait: bool | None = None

    def configure(self, **options: Any) -> None:  # noqa: ANN401
        self.config.update(options)

    def add_job(self, func: Any, trigger: Any = None, **options: Any) -> None:  # noqa: ANN401
        self.jobs.append((func, trigger, options))

    def start(self) -> None:
        self.started = True

    def shutdown(self, wait: bool = True) -> None:
        self.shutdown_wait = wait


def test_start_adds_one_job_that_never_overlaps_and_stop_shuts_it_down() -> None:
    fake = FakeScheduler()
    scheduler = WatcherScheduler(
        lambda: None,
        lambda: True,
        times=TIMES,
        timezone="Europe/Paris",
        scheduler_factory=lambda: fake,
    )

    scheduler.start()

    assert fake.started
    assert fake.config == {"timezone": PARIS}
    [(func, _trigger, options)] = fake.jobs
    assert func == scheduler.tick
    assert options["id"] == JOB_ID
    assert options["max_instances"] == 1
    assert options["coalesce"] is True  # several missed firings run once
    assert options["misfire_grace_time"] is None  # a missed firing runs late, never dropped
    scheduler.stop()
    assert fake.shutdown_wait is True  # a run in progress is waited for
    scheduler.stop()  # a second stop does nothing


def test_stop_before_start_does_nothing() -> None:
    WatcherScheduler(lambda: None, lambda: True, times=TIMES, timezone="UTC").stop()


def test_a_tick_runs_the_job_while_the_gate_is_green() -> None:
    runs: list[str] = []
    scheduler = WatcherScheduler(
        lambda: runs.append("run"), lambda: True, times=TIMES, timezone="UTC"
    )

    scheduler.tick()

    assert runs == ["run"]


@pytest.mark.parametrize("ready", [lambda: False, lambda: 1 / 0])
def test_a_tick_runs_nothing_while_the_gate_is_red(sink: RecordingSink, ready: Any) -> None:  # noqa: ANN401
    runs: list[str] = []
    scheduler = WatcherScheduler(lambda: runs.append("run"), ready, times=TIMES, timezone="UTC")

    scheduler.tick()

    assert runs == []
    [event] = sink.by_event(SKIPPED_EVENT)
    assert (event.component.value, event.status) == ("watcher", "gate_red")


def test_a_failing_run_is_emitted_and_never_raised(sink: RecordingSink) -> None:
    def boom() -> None:
        raise RuntimeError("the store is gone")

    WatcherScheduler(boom, lambda: True, times=TIMES, timezone="UTC").tick()

    [event] = sink.by_event(FAILED_EVENT)
    assert event.level == "error"
    assert event.payload == {"error_type": "RuntimeError"}


def test_the_real_background_scheduler_starts_and_stops() -> None:
    scheduler = WatcherScheduler(lambda: None, lambda: True, times=TIMES, timezone="Europe/Paris")

    scheduler.start()
    try:
        job = scheduler._scheduler.get_job(JOB_ID)  # noqa: SLF001 - the one APScheduler handle
        assert job.max_instances == 1
        assert job.coalesce is True
        assert job.next_run_time.astimezone(PARIS).strftime("%H:%M") in TIMES
    finally:
        started = time.monotonic()
        scheduler.stop()
    assert time.monotonic() - started < 5


def test_stop_asks_the_run_to_stop_before_waiting_for_it() -> None:
    order: list[str] = []
    fake = FakeScheduler()
    fake.shutdown = lambda wait=True: order.append(f"shutdown wait={wait}")  # type: ignore[method-assign]
    scheduler = WatcherScheduler(
        lambda: None,
        lambda: True,
        times=TIMES,
        timezone="UTC",
        scheduler_factory=lambda: fake,
        cancel=lambda: order.append("cancel"),
    )
    scheduler.start()

    scheduler.stop()

    assert order == ["cancel", "shutdown wait=True"]


def test_the_status_names_the_next_firing_while_running() -> None:
    now = datetime(2026, 9, 24, 3, 0, tzinfo=PARIS)
    scheduler = WatcherScheduler(
        lambda: None,
        lambda: True,
        times=TIMES,
        timezone="Europe/Paris",
        scheduler_factory=FakeScheduler,
        clock=lambda: now,
    )
    assert scheduler.status() == (False, None)

    scheduler.start()

    assert scheduler.status() == (True, datetime(2026, 9, 24, 6, 0, tzinfo=PARIS))
    scheduler.stop()
    assert scheduler.status() == (False, None)


def test_a_real_shutdown_waits_for_a_running_job() -> None:
    started, finished = threading.Event(), threading.Event()
    cancelled = threading.Event()

    def job() -> None:
        started.set()
        cancelled.wait(5)  # the stage stops once asked
        finished.set()

    scheduler = WatcherScheduler(
        job, lambda: True, times=TIMES, timezone="UTC", cancel=cancelled.set
    )
    scheduler.start()
    scheduler._scheduler.get_job(JOB_ID).modify(next_run_time=datetime.now(UTC))  # noqa: SLF001
    assert started.wait(5)

    scheduler.stop()

    assert finished.is_set()


def test_a_catch_up_start_queues_one_run_through_the_tick_now() -> None:
    fake = FakeScheduler()
    scheduler = WatcherScheduler(
        lambda: None,
        lambda: True,
        times=TIMES,
        timezone="Europe/Paris",
        scheduler_factory=lambda: fake,
    )

    scheduler.start(catch_up=True)

    [(_, cron, scheduled), (func, trigger, catch_up)] = fake.jobs
    assert scheduled["id"] == JOB_ID and cron is not None
    assert (func, trigger) == (scheduler.tick, None)  # no trigger: once, as soon as it starts
    assert catch_up["id"] == CATCH_UP_JOB_ID
    assert catch_up["misfire_grace_time"] is None


def test_a_plain_start_queues_no_catch_up() -> None:
    fake = FakeScheduler()

    WatcherScheduler(
        lambda: None, lambda: True, times=TIMES, timezone="UTC", scheduler_factory=lambda: fake
    ).start()

    assert [options["id"] for _, _, options in fake.jobs] == [JOB_ID]


def test_the_real_scheduler_runs_the_catch_up_in_its_thread_and_only_while_ready(
    sink: RecordingSink,
) -> None:
    ran = threading.Event()
    caller = threading.get_ident()
    threads: list[int] = []

    def job() -> None:
        threads.append(threading.get_ident())
        ran.set()

    scheduler = WatcherScheduler(job, lambda: True, times=TIMES, timezone="UTC")
    scheduler.start(catch_up=True)
    try:
        assert ran.wait(5)
    finally:
        scheduler.stop()
    assert threads and threads[0] != caller

    red_runs: list[str] = []
    red = WatcherScheduler(
        lambda: red_runs.append("run"), lambda: False, times=TIMES, timezone="UTC"
    )
    red.start(catch_up=True)
    deadline = time.monotonic() + 5
    while not sink.by_event(SKIPPED_EVENT) and time.monotonic() < deadline:
        time.sleep(0.01)
    red.stop()
    assert sink.by_event(SKIPPED_EVENT)  # the A4 readiness gates the catch-up too
    assert red_runs == []
