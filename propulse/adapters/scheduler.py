"""The Watcher's in-process schedule (story 2.3): APScheduler 3's ``BackgroundScheduler``.

One job fires at each configured ``HH:MM`` in the configured time zone (06:00 and 18:00
Europe/Paris as shipped), through an ``OrTrigger`` of cron triggers, so runs never overlap
(``max_instances=1``). A firing missed while the scheduler could not run (a sleeping machine,
a busy pool) runs late, however late (no misfire limit), and several missed firings collapse
into one run (``coalesce=True``). Started with ``catch_up``, one extra run is queued at once,
through the same tick, in the scheduler's own thread: boot is not held up. A tick while
its readiness is false (the keychain check, retro A4) runs nothing and emits
``watcher.run_skipped``; anything a run raises is emitted as ``watcher.run_failed`` by type
name and never reaches the scheduler. The
scheduler starts with the app; on shutdown it asks a run in progress to stop after its current
message, then waits for it. :meth:`WatcherScheduler.status` tells whether it runs and when it
fires next.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger

from propulse import observability
from propulse.domain.components import Component

JOB_ID: Final = "watcher"
CATCH_UP_JOB_ID: Final = "watcher_catch_up"
SKIPPED_EVENT: Final = "watcher.run_skipped"
FAILED_EVENT: Final = "watcher.run_failed"

type Job = Callable[[], object]
type Ready = Callable[[], bool]
type SchedulerFactory = Callable[[], Any]
type Cancel = Callable[[], None]
type Clock = Callable[[], datetime]


def _nothing() -> None:
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def build_trigger(times: Sequence[str], timezone: str) -> OrTrigger:
    """One cron trigger per ``HH:MM`` in ``timezone``, combined.

    Args:
        times: The daily run times, already validated as ``HH:MM``.
        timezone: An IANA time zone name.
    """
    zone = ZoneInfo(timezone)
    triggers = []
    for moment in times:
        hour, minute = moment.split(":")
        triggers.append(CronTrigger(hour=int(hour), minute=int(minute), timezone=zone))
    return OrTrigger(triggers)


def next_fire_time(trigger: OrTrigger, now: datetime) -> datetime | None:
    """When ``trigger`` fires next after ``now``; ``now`` is timezone-aware."""
    fired: datetime | None = trigger.get_next_fire_time(None, now)
    return fired


class WatcherScheduler:
    """Runs the Watcher's job on the schedule, while its readiness holds."""

    def __init__(
        self,
        job: Job,
        ready: Ready,
        *,
        times: Sequence[str],
        timezone: str,
        scheduler_factory: SchedulerFactory = BackgroundScheduler,
        cancel: Cancel = _nothing,
        clock: Clock = _utc_now,
    ) -> None:
        """Wire the schedule; nothing starts yet.

        Args:
            job: One scheduled run.
            ready: Whether the Watcher may run: the keychain check (retro A4).
            times: The daily run times, ``HH:MM``.
            timezone: Their IANA time zone.
            scheduler_factory: Builds the APScheduler scheduler; for tests.
            cancel: Asks a run in progress to stop soon; called first on :meth:`stop`.
            clock: Returns the current aware time, for the next firing.
        """
        self._job = job
        self._ready = ready
        self._trigger = build_trigger(times, timezone)
        self._timezone = ZoneInfo(timezone)
        self._factory = scheduler_factory
        self._cancel = cancel
        self._clock = clock
        self._scheduler: Any = None

    def start(self, *, catch_up: bool = False) -> None:
        """Start the scheduler thread with the scheduled job.

        Args:
            catch_up: Also queue one run now, through :meth:`tick` (so only while ready); it
                runs in the scheduler's thread, never in the caller's.
        """
        scheduler = self._factory()
        scheduler.configure(timezone=self._timezone)
        scheduler.add_job(
            self.tick,
            self._trigger,
            id=JOB_ID,
            name=JOB_ID,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=None,  # a missed firing runs late, never dropped
            replace_existing=True,
        )
        if catch_up:  # no trigger: APScheduler runs it once, as soon as the scheduler starts
            scheduler.add_job(
                self.tick,
                id=CATCH_UP_JOB_ID,
                name=CATCH_UP_JOB_ID,
                misfire_grace_time=None,
                replace_existing=True,
            )
        scheduler.start()
        self._scheduler = scheduler

    def stop(self) -> None:
        """Stop the scheduler: ask a run in progress to stop, then wait for it to finish.

        The wait is bounded: the run stops after its current message, and each mailbox call
        has its own timeout.
        """
        scheduler, self._scheduler = self._scheduler, None
        if scheduler is not None:
            self._cancel()
            scheduler.shutdown(wait=True)

    def status(self) -> tuple[bool, datetime | None]:
        """Whether the schedule runs, and when it fires next (``None`` when it does not)."""
        if self._scheduler is None:
            return False, None
        return True, next_fire_time(self._trigger, self._clock())

    def tick(self) -> None:
        """One scheduled firing: run the job when ready; never raises."""
        try:
            green = self._ready()
        except Exception:  # a failing check is a red gate; the gate reports its own failures
            green = False
        if not green:
            observability.emit(
                SKIPPED_EVENT, component=Component.WATCHER, level="warning", status="gate_red"
            )
            return
        try:
            self._job()
        except Exception as err:  # the scheduler thread must outlive any one run
            observability.emit(
                FAILED_EVENT,
                component=Component.WATCHER,
                level="error",
                status="failed",
                payload=observability.describe_error(err),
            )
