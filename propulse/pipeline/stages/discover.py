"""The discover stage: overnight, the mailbox becomes a list of Offers (story 2.3, ADR-0003).

One run reads the job-alert e-mails received since the day before the last run whose fetch
completed (``first_run_days`` back on the first one, never more than
:data:`~propulse.domain.watcher.MAX_LOOKBACK_DAYS` back), through the :class:`MailboxPort`. A
manual run may name its own first day (``--since``): within
:data:`~propulse.domain.watcher.MAX_LOOKBACK_DAYS` of today in the Watcher's time zone and not
after it, checked against the run's own start once the run holds the lock; the run then reads
from the earlier of that day and the computed one, so no day is left unread. The run event
records the day read (``since``) and whether a named day moved it (``since_overridden``). It
parses each into cards and adds every card through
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
  never a silent empty result. The cards that could be read are kept. The
  run names each such digest by its ``Date`` header, with its counts (``offending_digests``),
  and so does its event;
- ``failed``: the store failed while the run added Offers (the row records the counts so far,
  then the error is raised);
- ``interrupted``: the stage was asked to stop (the app is stopping) before or during the run;
  it does not make the Source degraded, and the next run reads the same days again;
- ``ok`` otherwise.

Quick fix QF-1: a card whose title or company is digest chrome
(:func:`~propulse.domain.digest_chrome.chrome_match`), whatever parser produced it, is refused
and counted apart (``chrome_refused`` in the run event), never as unparsed: it does not make the
digest ``format_changed``. Each digest with refusals emits ``watcher.chrome_refused`` (info) with
the refused cards' native ids and, for each, whether only one of its two fields was chrome
(``partial``), so a real job is never lost without a trace; never a URL nor any text.

A notice from an allowed sender (no job link at all), a message Gmail does not vouch for
(``watcher.unauthenticated``, a warning), an oversize message (or one of unknown size) and one
whose fetch brought back no body are left aside and counted as ``ignored``. Only counts, hashes
and type names are emitted: no Offer text, no URL, no subject, no body. Runs never overlap: a
scheduled run waits for the one in progress; a manual run is refused with :class:`WatcherBusy`
instead of queueing.
"""

import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, tzinfo
from email.parser import BytesHeaderParser
from typing import Final

from propulse import observability
from propulse.domain.careers import DegradedSource
from propulse.domain.components import Component
from propulse.domain.digest_chrome import ChromeMatch, chrome_match
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.watcher import (
    INTERRUPTED,
    QUIET_STATUSES,
    CareersDegraded,
    DigestProblem,
    ParsedDigest,
    WatcherRun,
    WatcherState,
    WatcherStatus,
    WatcherTrigger,
    careers_degraded,
    check_since,
    date_header_utc,
    needs_catch_up,
    since_date,
    watcher_state,
)
from propulse.ports.errors import (
    MailboxAuthFailed,
    MailboxConfigRejected,
    MailboxUnavailable,
    StoreError,
    WatcherBusy,
    WatcherSinceInvalid,
)
from propulse.ports.mailbox import DigestParser, MailboxPort, WatcherRunRepository
from propulse.ports.offers import OfferRepository

RUN_EVENT: Final = "watcher.run"
FORMAT_CHANGED_EVENT: Final = "watcher.format_changed"
UNAUTHENTICATED_EVENT: Final = "watcher.unauthenticated"
CHROME_REFUSED_EVENT: Final = "watcher.chrome_refused"
MAX_TRACED_ID: Final = 32
ENQUEUE_FAILED_EVENT: Final = "watcher.enqueue_failed"
HEALTH_READ_FAILED_EVENT: Final = "careers.health_read_failed"
FORMAT_CHANGED: Final = "format_changed"
SNIPPET_ONLY: Final = "snippet_only"
STOPPED: Final = "Stopped"
UNREADABLE_DIGEST: Final = "digest format changed, the parser failed on it"
BUSY_MESSAGE: Final = "a run is in progress; retry in a minute"

type Clock = Callable[[], datetime]
type ScheduleStatus = Callable[[], tuple[bool, datetime | None]]
type DegradedReader = Callable[[], Sequence[DegradedSource]]


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _ignore(offer: Offer) -> None:
    return None


def _none_degraded() -> Sequence[DegradedSource]:
    return ()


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
        self.chrome_refused = 0
        self.format_changed = False
        self.offending: list[DigestProblem] = []
        self.since: date | None = None
        self.since_overridden = False

    def offend(self, problem: DigestProblem) -> None:
        """Note a digest whose format changed; the run is ``format_changed``."""
        self.format_changed = True
        self.offending.append(problem)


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
        timezone: tzinfo = UTC,
        careers_degraded: DegradedReader = _none_degraded,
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
            timezone: The Watcher's configured time zone: a named ``since`` is checked against
                today there.
            careers_degraded: The employers' careers sources degraded now (story 8.5), for
                :meth:`state`; none by default.
        """
        self._mailbox = mailbox
        self._parse = parse
        self._offers = offers
        self._runs = runs
        self._first_run_days = first_run_days
        self._on_created = on_created
        self._clock = clock
        self._timezone = timezone
        self._careers_degraded = careers_degraded
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._schedule: ScheduleStatus = _no_schedule

    def attach_schedule(self, status: ScheduleStatus) -> None:
        """Report ``status`` (running, next firing) in :meth:`state`."""
        self._schedule = status

    def needs_catch_up(self) -> bool:
        """Whether the last completed fetch is missing or older than 12 hours (boot catch-up).

        Without mailbox credentials the answer is ``False``: a run could only record
        ``unconfigured`` again. A store that cannot be read answers ``False`` too: a run would
        fail on it as well, and the scheduled runs report that.
        """
        if not self._mailbox.is_configured():
            return False
        try:
            return needs_catch_up(self._runs.last_fetched(), self._clock())
        except StoreError:
            return False

    def request_stop(self) -> None:
        """Ask a run in progress to stop after its current message; later runs stop at once."""
        self._stop.set()

    def run(self, trigger: WatcherTrigger, since: date | None = None) -> WatcherRun:
        """Run once and record it; mailbox failures become a degraded run, never a raise.

        Args:
            trigger: ``schedule`` waits for a run in progress; ``manual`` does not.
            since: A first day to read for this run only; the run reads from the earlier of
                it and the computed one.

        Returns:
            The recorded run.

        Raises:
            WatcherSinceInvalid: ``since`` is after today or more than
                :data:`~propulse.domain.watcher.MAX_LOOKBACK_DAYS` before it, in the Watcher's
                time zone; nothing was done.
            WatcherBusy: A manual run while another run is in progress; nothing was done.
            StoreError: The store could not be read or written; a ``failed`` run was recorded
                when the store still accepted it.
        """
        if since is not None:
            self._check_since(since, self._clock())
        if not self._lock.acquire(blocking=trigger == "schedule"):
            raise WatcherBusy(BUSY_MESSAGE)
        try:
            return self._run(trigger, since)
        finally:
            self._lock.release()

    def _check_since(self, since: date, now: datetime) -> None:
        try:
            check_since(since, now.astimezone(self._timezone).date())
        except ValueError as err:
            raise WatcherSinceInvalid(str(err)) from err

    def _run(self, trigger: WatcherTrigger, since: date | None) -> WatcherRun:
        started = self._clock()
        if since is not None:
            self._check_since(since, started)  # again, on the run's own start, under the lock
        clock_start = time.monotonic()
        tally = _Tally()
        try:
            status, error_kind = self._collect(started, tally, since)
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
            offending_digests=tuple(tally.offending),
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
        """The Source state, the last run, the last pull, the schedule and degraded careers sites.

        The degraded careers sites are read on their own: a failure there is emitted
        (``careers.health_read_failed``) and reports none, never failing the whole state.

        Raises:
            StoreError: The runs could not be read.
        """
        running, next_run = self._schedule()
        runs = self._runs.snapshot()  # one read: the three runs agree
        return watcher_state(
            runs.latest,
            runs.last_success,
            schedule_running=running,
            next_run=next_run,
            last_settled=runs.last_settled,
            degraded=self._degraded_sites(),
        )

    def _degraded_sites(self) -> tuple[CareersDegraded, ...]:
        try:
            return careers_degraded(self._careers_degraded())
        except StoreError as err:
            observability.emit(
                HEALTH_READ_FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                status="failed",
                payload=observability.describe_error(err),
            )
            return ()

    def _collect(
        self, started: datetime, tally: _Tally, since: date | None
    ) -> tuple[WatcherStatus, str | None]:
        if self._stop.is_set():
            return INTERRUPTED, STOPPED
        if not self._mailbox.is_configured():
            return "unconfigured", None
        computed = since_date(
            self._runs.last_fetched(), started.astimezone(UTC).date(), self._first_run_days
        )
        tally.since = computed if since is None else min(since, computed)
        tally.since_overridden = tally.since != computed
        try:
            fetched = self._mailbox.fetch(tally.since)
        except MailboxAuthFailed as err:
            return "degraded_auth", type(err).__name__
        except MailboxConfigRejected as err:
            return "degraded_config", type(err).__name__
        except MailboxUnavailable as err:
            return "degraded_unreachable", type(err).__name__
        tally.ignored += fetched.oversize + fetched.bodiless
        tally.beyond_cap = fetched.beyond_cap
        for raw in fetched.messages:
            if self._stop.is_set():
                return INTERRUPTED, STOPPED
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
            problem = DigestProblem(sent_at=_raw_sent_at(raw), cards=0, unparsed=1)
            tally.offend(problem)
            _emit_format_changed(short_hash(raw), UNREADABLE_DIGEST, problem, type(err).__name__)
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
        kept = _refuse_chrome(digest, tally)
        tally.cards += len(kept)
        tally.unparsed += digest.unparsed
        for raw in kept:
            outcome = self._offers.add(raw, hydration=SNIPPET_ONLY, description=None)
            if outcome.created:
                tally.created += 1
                self._hand_over(outcome.offer)
            else:
                tally.duplicates += 1
        message = digest.problem
        if message is not None:
            problem = DigestProblem(
                sent_at=digest.sent_at, cards=len(digest.cards), unparsed=digest.unparsed
            )
            tally.offend(problem)
            _emit_format_changed(digest.digest_hash, message, problem, None)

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


def _traceable(native_id: str) -> str:
    """A native id as an event may carry it: a short plain id, else its hash (never a URL)."""
    plain = native_id.isascii() and native_id.isalnum() and len(native_id) <= MAX_TRACED_ID
    return native_id if plain else short_hash(native_id)


def _refuse_chrome(digest: ParsedDigest, tally: _Tally) -> tuple[RawOffer, ...]:
    """The digest's cards without the chrome ones, each refusal counted and traced (QF-1)."""
    kept: list[RawOffer] = []
    refused: list[tuple[str, bool]] = []
    for card in digest.cards:
        match = chrome_match(card.title, card.company)
        if match is ChromeMatch.NONE:
            kept.append(card)
        else:
            refused.append((_traceable(card.native_id), match is ChromeMatch.PARTIAL))
    if refused:
        tally.chrome_refused += len(refused)
        observability.emit(
            CHROME_REFUSED_EVENT,
            component=Component.WATCHER,
            input_hash=digest.digest_hash,
            status="refused",
            payload={
                "count": len(refused),
                "native_ids": [native_id for native_id, _ in refused],
                "partial": [partial for _, partial in refused],
            },
        )
    return tuple(kept)


def _raw_sent_at(raw: bytes) -> datetime | None:
    """The ``Date`` header of a message the parser failed on, best effort; ``None`` if unread."""
    try:
        header = BytesHeaderParser().parsebytes(raw).get("Date")
        return None if header is None else date_header_utc(str(header))
    except Exception:  # a message the parser failed on may break the header parser too
        return None


def _elapsed_ms(clock_start: float) -> int:
    return int((time.monotonic() - clock_start) * 1000)


def _emit_format_changed(
    digest_hash: str, message: str, problem: DigestProblem, error_type: str | None
) -> None:
    observability.emit(
        FORMAT_CHANGED_EVENT,
        component=Component.WATCHER,
        level="error",
        input_hash=digest_hash,
        status=FORMAT_CHANGED,
        payload={
            "message": message,
            "digest_date": problem.date_label,
            "cards": problem.cards,
            "unparsed": problem.unparsed,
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
            "chrome_refused": tally.chrome_refused,
            "error_kind": run.error_kind,
            "format_changed_digests": tuple(item.label for item in run.offending_digests),
            "since": None if tally.since is None else tally.since.isoformat(),
            "since_overridden": tally.since_overridden,
        },
    )
