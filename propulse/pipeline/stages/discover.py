"""The discover stage: overnight, the mailbox becomes a list of Offers (story 2.3, ADR-0003).

One run reads the job-alert e-mails received since the day before the last run whose fetch
completed (``first_run_days`` back on the first one, never more than 30 days back) through the
:class:`MailboxPort`, parses each into cards and adds every card through
``OfferRepository.add(raw, hydration="snippet_only", description=None)``: the same two
deduplication keys as a manual Offer. Each new Offer is handed to ``on_created``, the Scorer's
queue.

Every run appends one ``watcher_runs`` row and emits ``watcher.run`` with its counts:

- ``unconfigured``: no address or password reached ProPulse; nothing is connected;
- ``degraded_unreachable`` / ``degraded_auth`` / ``degraded_config``: the mailbox could not be
  read (the network, the login, or the folder or a search refused); nothing is raised, the
  pipeline keeps running;
- ``format_changed``: a digest yielded no card, a card could not be read, or the parser failed
  on a message; each such digest also emits ``watcher.format_changed`` at level ``error``,
  never a silent empty result. The cards that could be read are kept;
- ``failed``: the store failed while the run added Offers (the row records the counts so far,
  then the error is raised), or the stage was asked to stop mid-run;
- ``ok`` otherwise.

A notice from an allowed sender (no job link at all), a message Gmail does not vouch for
(``watcher.unauthenticated``, a warning) and an oversize message are left aside and counted as
``ignored``. Only counts, hashes and type names are emitted: no Offer text, no URL, no subject,
no body. Runs never overlap: a scheduled run waits for the one in progress; a manual run is
refused with :class:`WatcherBusy` instead of queueing.
"""

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.domain.watcher import (
    ParsedDigest,
    WatcherRun,
    WatcherState,
    WatcherStatus,
    WatcherTrigger,
    since_date,
    watcher_state,
)
from propulse.ports.errors import (
    MailboxAuthFailed,
    MailboxConfigRejected,
    MailboxUnavailable,
    StoreError,
    WatcherBusy,
)
from propulse.ports.mailbox import DigestParser, MailboxPort, WatcherRunRepository
from propulse.ports.offers import OfferRepository

RUN_EVENT: Final = "watcher.run"
FORMAT_CHANGED_EVENT: Final = "watcher.format_changed"
UNAUTHENTICATED_EVENT: Final = "watcher.unauthenticated"
ENQUEUE_FAILED_EVENT: Final = "watcher.enqueue_failed"
FORMAT_CHANGED: Final = "format_changed"
SNIPPET_ONLY: Final = "snippet_only"
STOPPED: Final = "Stopped"
UNREADABLE_DIGEST: Final = "digest format changed, the parser failed on it"
BUSY_MESSAGE: Final = "a run is in progress; retry in a minute"
QUIET_STATUSES: Final = frozenset({"ok", "unconfigured"})

type Clock = Callable[[], datetime]
type ScheduleStatus = Callable[[], tuple[bool, datetime | None]]


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _ignore(offer: Offer) -> None:
    return None


def _no_schedule() -> tuple[bool, datetime | None]:
    return False, None


class _Tally:
    """The counts of one run, as it goes."""

    def __init__(self) -> None:
        self.messages = 0
        self.cards = 0
        self.created = 0
        self.duplicates = 0
        self.unparsed = 0
        self.ignored = 0
        self.beyond_cap = 0
        self.format_changed = False


class DiscoverStage:
    """Reads the mailbox into Offers; one run at a time."""

    def __init__(
        self,
        mailbox: MailboxPort,
        parse: DigestParser,
        offers: OfferRepository,
        runs: WatcherRunRepository,
        *,
        first_run_days: int,
        on_created: Callable[[Offer], None] = _ignore,
        clock: Clock = _system_clock,
    ) -> None:
        """Wire the stage.

        Args:
            mailbox: The read-only mailbox.
            parse: Reads one raw e-mail; ``None`` when it is not from an allowed sender.
            offers: The Offer store.
            runs: The run records.
            first_run_days: How many days back the first run reads.
            on_created: Called with each new Offer, after it is stored.
            clock: Returns the current UTC time.
        """
        self._mailbox = mailbox
        self._parse = parse
        self._offers = offers
        self._runs = runs
        self._first_run_days = first_run_days
        self._on_created = on_created
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._schedule: ScheduleStatus = _no_schedule

    def attach_schedule(self, status: ScheduleStatus) -> None:
        """Report ``status`` (running, next firing) in :meth:`state`."""
        self._schedule = status

    def request_stop(self) -> None:
        """Ask a run in progress to stop after its current message; later runs stop at once."""
        self._stop.set()

    def run(self, trigger: WatcherTrigger) -> WatcherRun:
        """Run once and record it; mailbox failures become a degraded run, never a raise.

        Args:
            trigger: ``schedule`` waits for a run in progress; ``manual`` does not.

        Returns:
            The recorded run.

        Raises:
            WatcherBusy: A manual run while another run is in progress; nothing was done.
            StoreError: The store could not be read or written; a ``failed`` run was recorded
                when the store still accepted it.
        """
        if not self._lock.acquire(blocking=trigger == "schedule"):
            raise WatcherBusy(BUSY_MESSAGE)
        try:
            return self._run(trigger)
        finally:
            self._lock.release()

    def _run(self, trigger: WatcherTrigger) -> WatcherRun:
        started = self._clock()
        clock_start = time.monotonic()
        tally = _Tally()
        try:
            status, error_kind = self._collect(started, tally)
        except StoreError as err:
            self._record_failure(trigger, started, tally, err, clock_start)
            raise
        run = self._build(trigger, started, tally, status, error_kind)
        self._runs.record(run)
        _emit_run(run, tally, _elapsed_ms(clock_start))
        return run

    def _build(
        self,
        trigger: WatcherTrigger,
        started: datetime,
        tally: _Tally,
        status: WatcherStatus,
        error_kind: str | None,
    ) -> WatcherRun:
        return WatcherRun(
            id=uuid7(),
            started_at=started,
            finished_at=self._clock(),
            trigger=trigger,
            status=status,
            messages=tally.messages,
            cards=tally.cards,
            created=tally.created,
            duplicates=tally.duplicates,
            unparsed=tally.unparsed,
            ignored=tally.ignored,
            error_kind=error_kind,
        )

    def _record_failure(
        self,
        trigger: WatcherTrigger,
        started: datetime,
        tally: _Tally,
        error: StoreError,
        clock_start: float,
    ) -> None:
        """Record a ``failed`` run with the counts so far; a failure here is a note on ``error``."""
        run = self._build(trigger, started, tally, "failed", type(error).__name__)
        try:
            self._runs.record(run)
        except StoreError:
            error.add_note("the failed Watcher run could not be recorded either")
            return
        _emit_run(run, tally, _elapsed_ms(clock_start))

    def state(self) -> WatcherState:
        """The Source state, the last run, the last successful pull and the schedule.

        Raises:
            StoreError: The store could not be read.
        """
        running, next_run = self._schedule()
        return watcher_state(
            self._runs.latest(),
            self._runs.last_success(),
            schedule_running=running,
            next_run=next_run,
        )

    def _collect(self, started: datetime, tally: _Tally) -> tuple[WatcherStatus, str | None]:
        if self._stop.is_set():
            return "failed", STOPPED
        if not self._mailbox.is_configured():
            return "unconfigured", None
        since = since_date(
            self._runs.last_fetched(), started.astimezone(UTC).date(), self._first_run_days
        )
        try:
            fetched = self._mailbox.fetch(since)
        except MailboxAuthFailed as err:
            return "degraded_auth", type(err).__name__
        except MailboxConfigRejected as err:
            return "degraded_config", type(err).__name__
        except MailboxUnavailable as err:
            return "degraded_unreachable", type(err).__name__
        tally.ignored += fetched.oversize
        tally.beyond_cap = fetched.beyond_cap
        for raw in fetched.messages:
            if self._stop.is_set():
                return "failed", STOPPED
            self._read(raw, tally)
        if tally.format_changed:
            return FORMAT_CHANGED, FORMAT_CHANGED
        return "ok", None

    def _read(self, raw: bytes, tally: _Tally) -> None:
        """Parse one message and store its cards; a parser failure is an unreadable digest."""
        try:
            digest = self._parse(raw)
        except Exception as err:  # one bad message must not stop the others
            tally.messages += 1
            tally.unparsed += 1
            tally.format_changed = True
            _emit_format_changed(short_hash(raw), UNREADABLE_DIGEST, 0, 1, type(err).__name__)
            return
        if digest is None:
            return
        if digest.kind == "unauthenticated":
            tally.ignored += 1
            observability.emit(
                UNAUTHENTICATED_EVENT,
                component=Component.WATCHER,
                level="warning",
                input_hash=digest.digest_hash,
                status="ignored",
            )
            return
        if digest.kind == "not_digest":
            tally.ignored += 1
            return
        self._store(digest, tally)

    def _store(self, digest: ParsedDigest, tally: _Tally) -> None:
        tally.messages += 1
        tally.cards += len(digest.cards)
        tally.unparsed += digest.unparsed
        for raw in digest.cards:
            outcome = self._offers.add(raw, hydration=SNIPPET_ONLY, description=None)
            if outcome.created:
                tally.created += 1
                self._hand_over(outcome.offer)
            else:
                tally.duplicates += 1
        problem = digest.problem
        if problem is not None:
            tally.format_changed = True
            _emit_format_changed(
                digest.digest_hash, problem, len(digest.cards), digest.unparsed, None
            )

    def _hand_over(self, offer: Offer) -> None:
        try:
            self._on_created(offer)
        except Exception as err:  # the Offer is stored: the run must not fail on this
            observability.emit(
                ENQUEUE_FAILED_EVENT,
                component=Component.WATCHER,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )


def _elapsed_ms(clock_start: float) -> int:
    return int((time.monotonic() - clock_start) * 1000)


def _emit_format_changed(
    digest_hash: str, message: str, cards: int, unparsed: int, error_type: str | None
) -> None:
    observability.emit(
        FORMAT_CHANGED_EVENT,
        component=Component.WATCHER,
        level="error",
        input_hash=digest_hash,
        status=FORMAT_CHANGED,
        payload={
            "message": message,
            "cards": cards,
            "unparsed": unparsed,
            "error_type": error_type,
        },
    )


def _emit_run(run: WatcherRun, tally: _Tally, duration_ms: int) -> None:
    level: observability.Level = "info" if run.status in QUIET_STATUSES else "warning"
    observability.emit(
        RUN_EVENT,
        component=Component.WATCHER,
        level=level,
        status=run.status,
        duration_ms=duration_ms,
        payload={
            "trigger": run.trigger,
            "messages": run.messages,
            "cards": run.cards,
            "created": run.created,
            "duplicates": run.duplicates,
            "unparsed": run.unparsed,
            "ignored": run.ignored,
            "capped": tally.beyond_cap > 0,
            "beyond_cap": tally.beyond_cap,
            "error_kind": run.error_kind,
        },
    )
