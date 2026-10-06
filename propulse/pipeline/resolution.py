"""Resolution: a scored digest offer finds its posting, as a candidate (ADR-0010, story 8.3b).

:class:`ResolveStage` resolves one Offer whose company matches a registry alias: in one careers
fetcher run, keyed by :func:`~propulse.domain.resolution.resolution_run_key`, it indexes the
employer's postings (for a Workday employer, its sitemaps and the ``/wday/cxs`` search for the
Offer's title, merged), ranks them against the Offer, and appends the attempt and its
candidates. An attempt already stored under the run key short-circuits: nothing is fetched and
nothing is written; but an ``employer_unreachable`` latest attempt never does, its retry is
keyed with a suffix (:func:`~propulse.domain.resolution.retry_run_key`). Candidates are
proposals: the Offer's hydration, description and apply URL are never touched.

Story 8.4a: right after an attempt finds candidates, in the same careers run, the Offer's
first undecided candidate (rank 1 unless a match decision bars it, story 8.4b) is read with the
reader for the employer's ATS kind and appended as a posting read (``offer.posting_read`` emits
its status, host and description length, never its text). An attempt that short-circuits is
read in a run of its own when that candidate has no ``ok`` read: never read, or last read
``unreachable`` longer than ``RETRY_AFTER`` ago, so an ``unreachable`` read a rejection left on
rank 2 is retried too. A read that is ``unparseable`` or ``empty_description`` is not retried
here; a rejection reads the next candidates through :meth:`ResolveStage.read_rank`.

:class:`ResolutionWorker` is the FIFO thread that drains the Offers to resolve.
:meth:`ResolutionWorker.enqueue_if_eligible` queues an Offer the Scorer hands over only when
its company matches a registry alias and its Score is at or above the threshold, or it has too
little text to score whatever its older Score (quick fix QF-2, Story 8.3 AC 1 as amended), so
no other Offer ever causes a request. That queue is only a fast path: at start and every
``sweep_s``, the worker sweeps the store (``ResolutionRepository.due``) for every Offer whose
latest Score reaches the threshold or whose text is too thin to score, and whose company
matches an alias, with no attempt yet or an
``employer_unreachable`` one older than :data:`~propulse.domain.resolution.RETRY_AFTER`, or
with candidates whose top one still needs reading (story 8.4a). The registry is read when it
is needed, once per sweep and per Offer resolved (story 8.6a: the file merged with the entries
Bruno accepted in the app), so an acceptance takes effect without a restart. When a sweep
leaves the queue empty, the worker starts the board probe (story 8.6a) in a thread of its own,
at most every ``probe_check_s`` and only after a sweep that succeeded: after the declared reads,
never before them, and never in their way (the probe gates itself on the interval it keeps in
the store, and stops between two tries once the worker stops). An
Offer scored before the resolver existed, or still queued at a stop, is found again. The
worker never dies on one Offer: an error is emitted as ``offer.resolve_failed``, by type name
only, and the next Offer is resolved.

Story 8.5: each index read, and each candidate read, appends what it says about its source's
health (``careers_health``: ``sitemap`` or ``board`` for the index, ``cxs`` for the Workday
search, ``detail`` for a posting read; see :func:`~propulse.domain.careers.health_of`). An
``unreachable`` read appends nothing. The first ``degraded`` row of a streak emits
``careers.employer_degraded`` once, and the ``ok`` row that closes it
``careers.employer_recovered`` once. A detail is ``degraded`` only once
:data:`~propulse.domain.careers.DETAIL_STREAK` distinct postings of one employer were read
``unparseable`` in a row (``posting_not_listed`` and ``empty_description`` never count; the
count is kept in memory, so a restart starts it again, and only an ``ok`` posting read resets
it); an ``ok`` index read of the employer clears its detail alarm (a recorded degraded streak)
but keeps the count, and clears nothing while the count still shows the reader broken.
A health store failure is emitted (``careers.health_write_failed``)
and never stops the resolution. The Workday search is fallback-first: its result is merged
with the sitemaps' only when it is ``ok``; otherwise the sitemaps' result is used alone, and
the Offer falls to the paste when that finds nothing.

Offer text is never emitted: the ``offer.resolved`` entry carries the title's hash, the
employer's registry name, the status, the index's cause and the counts.
"""

import queue
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.careers import (
    DETAIL_STREAK,
    POSTING_UNPARSEABLE,
    Health,
    HealthObservation,
    HealthSource,
    HealthStatus,
    IndexResult,
    IndexStatus,
    detail_health,
    health_of,
    merge_index_results,
)
from propulse.domain.components import Component
from propulse.domain.employers import (
    BOARD_KINDS,
    AtsKind,
    Employer,
    EmployerRegistry,
    RegistryLike,
    entry_hash,
    registry_now,
)
from propulse.domain.hashing import short_hash
from propulse.domain.hosts import host_of
from propulse.domain.offers import Offer
from propulse.domain.posting_match import next_undecided
from propulse.domain.postings import (
    PostingRead,
    ReadStatus,
    StoredPostingRead,
    posting_read_run_key,
)
from propulse.domain.resolution import (
    RETRY_AFTER,
    Candidate,
    NewResolutionAttempt,
    ResolutionAttempt,
    ResolutionStatus,
    rank_candidates,
    resolution_input_hash,
    resolution_outcome,
    resolution_run_key,
    retry_run_key,
)
from propulse.domain.scorable import has_insufficient_text
from propulse.domain.scoring import OfferScore
from propulse.pipeline.results import ScoreResult
from propulse.ports.careers import CareersFetcher, CareersRun
from propulse.ports.careers_health import CareersHealthRepository
from propulse.ports.errors import StoreError
from propulse.ports.offers import OfferRepository
from propulse.ports.posting_matches import PostingMatchRepository
from propulse.ports.postings import PostingReadRepository
from propulse.ports.resolution import ResolutionRepository

RESOLVED_EVENT: Final = "offer.resolved"
POSTING_READ_EVENT: Final = "offer.posting_read"
DEGRADED_EVENT: Final = "careers.employer_degraded"
RECOVERED_EVENT: Final = "careers.employer_recovered"
HEALTH_FAILED_EVENT: Final = "careers.health_write_failed"
UNKNOWN_HOST: Final = "-"
FAILED_EVENT: Final = "offer.resolve_failed"
STOP_TIMEOUT_EVENT: Final = "offer.resolve_worker_stop_timeout"
MAX_PAYLOAD_TEXT: Final = 200
STOP_TIMEOUT_S: Final = 5.0
QUEUE_POLL_S: Final = 0.5
SWEEP_S: Final = 3600.0
SWEEP_FAILED_EVENT: Final = "offer.resolve_sweep_failed"
PARKED_EVENT: Final = "offer.resolve_parked"
PROBE_FAILED_EVENT: Final = "careers.probe_failed"
PROBE_CHECK_S: Final = 600.0
"""How often, at most, the idle worker asks the board probe whether it is due (story 8.6a);
the probe's own interval is ``careers.toml``'s ``probe_interval_hours``, kept in the store."""
MAX_FAILURES: Final = 3
"""Consecutive raising resolves after which an Offer is set aside until the next start."""

type IndexReader = Callable[[CareersRun, Employer], IndexResult]
type WorkdaySearch = Callable[[CareersRun, Employer, str], IndexResult]
type Resolver = Callable[[Offer], ResolutionAttempt | None]
type PostingReader = Callable[[CareersRun, Employer, Candidate], PostingRead]
type Monotonic = Callable[[], float]
type WallClock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ResolveStage:
    """Resolves one Offer against its registry employer's published postings."""

    def __init__(
        self,
        registry: RegistryLike,
        fetcher: CareersFetcher,
        resolutions: ResolutionRepository,
        *,
        index: IndexReader,
        search: WorkdaySearch,
        postings: PostingReadRepository | None = None,
        read: PostingReader | None = None,
        decisions: PostingMatchRepository | None = None,
        health: CareersHealthRepository | None = None,
        now: WallClock = _utc_now,
    ) -> None:
        """Wire the stage.

        Args:
            registry: The validated employer registry, or what reads it now (story 8.6a: the
                file merged with the accepted entries), read for each Offer.
            fetcher: Opens the careers run every read goes through.
            resolutions: The attempts, appended and checked by run key.
            index: Reads an employer's posting index through a run.
            search: Asks a Workday employer's ``/wday/cxs`` search through a run.
            postings: The posting reads, appended and checked; with ``read``, without which no
                posting is read.
            read: Reads one candidate's posting through a run (story 8.4a).
            decisions: The match decisions (story 8.4b), so the candidate read is the Offer's
                first undecided one; without them, rank 1.
            health: The careers health observations (story 8.5); without it none is kept.
            now: The timezone-aware wall clock, for the retry delays.
        """
        self._now = now
        self._health = health
        self._detail_lock = threading.Lock()
        self._unparseable: Mapping[str, frozenset[str]] = MappingProxyType({})
        """Per employer, the distinct postings read ``unparseable`` in a row."""
        self._decisions = decisions
        self._postings = postings
        self._read_posting = read
        self._registry = registry
        self._fetcher = fetcher
        self._resolutions = resolutions
        self._index = index
        self._search = search

    def run(self, offer: Offer) -> ResolutionAttempt | None:
        """Resolve ``offer``; nothing is sent for a company the registry does not declare.

        Returns:
            The stored attempt; ``None`` when no alias matches, an attempt under the same run
            key is already stored, or the latest attempt with the same inputs is an
            ``employer_unreachable`` younger than ``RETRY_AFTER``: nothing is fetched then.

        Raises:
            StoreError: The attempts could not be read or written.
        """
        employer = registry_now(self._registry).employer_for(offer.company)
        if employer is None:
            return None
        input_hash = resolution_input_hash(offer, entry_hash(employer))
        run_key = self._run_key(offer, input_hash, resolution_run_key(offer, entry_hash(employer)))
        if run_key is None:
            return None
        if self._resolutions.exists(run_key):
            self._read_stored(offer, employer, input_hash)
            return None
        with self._fetcher.run(run_key) as run:
            index = self._read(run, employer, offer.title, run_key)
            candidates = rank_candidates(offer, index.postings)
            status, cause = resolution_outcome(index, candidates)
            attempt = self._resolutions.add_attempt(
                NewResolutionAttempt(
                    offer_id=offer.id,
                    run_key=run_key,
                    input_hash=input_hash,
                    employer=employer.name,
                    status=status,
                    cause=cause,
                    postings_seen=len(index.postings),
                ),
                candidates,
            )
            observability.emit(
                RESOLVED_EVENT,
                component=Component.CAREERS,
                offer_id=offer.id,
                run_key=run_key,
                input_hash=attempt.input_hash,
                status=status.value,
                payload={
                    "employer": employer.name[:MAX_PAYLOAD_TEXT],
                    "title_hash": short_hash(offer.title),
                    "candidates": len(candidates),
                    "postings": len(index.postings),
                    "index_status": index.status.value,
                    **({"cause": cause} if cause else {}),
                },
            )
            if status is ResolutionStatus.CANDIDATES_FOUND:
                candidate = self._next_candidate(attempt)
                if candidate is not None:
                    self.read_rank(run, employer, attempt, candidate.rank)
        return attempt

    def _next_candidate(self, attempt: ResolutionAttempt) -> Candidate | None:
        """The attempt's first candidate no match decision of its Offer bars, or ``None``."""
        decided = () if self._decisions is None else self._decisions.for_offer(attempt.offer_id)
        return next_undecided(attempt, decided)

    def _reading(self) -> tuple[PostingReadRepository, PostingReader] | None:
        """The posting reads and the reader, when both are wired."""
        if self._postings is None or self._read_posting is None:
            return None
        return self._postings, self._read_posting

    def _read_stored(self, offer: Offer, employer: Employer, input_hash: str) -> None:
        """Read the first undecided candidate of the Offer's latest attempt when it needs it.

        Only when that attempt has the same inputs (``input_hash``) and found candidates,
        whatever its run key (a retry's included), and that candidate has no ``ok`` read and
        either was never read or was last read ``unreachable`` before ``RETRY_AFTER``.
        The read is keyed by that attempt's run key and goes through a run of its own.
        """
        reading = self._reading()
        if reading is None:
            return
        latest = self._resolutions.latest_for_offer(offer.id)
        if (
            latest is None
            or latest.input_hash != input_hash
            or latest.status is not ResolutionStatus.CANDIDATES_FOUND
        ):
            return
        candidate = self._next_candidate(latest)
        if candidate is None or not self._read_due(
            reading[0], offer.id, latest.run_key, candidate.rank
        ):
            return
        with self._fetcher.run(posting_read_run_key(latest.run_key)) as run:
            self.read_rank(run, employer, latest, candidate.rank)

    def _read_due(
        self, postings: PostingReadRepository, offer_id: UUID, run_key: str, rank: int
    ) -> bool:
        """Whether the candidate ``rank`` has no ``ok`` read and may be read again."""
        if postings.latest_ok_for(offer_id, run_key, rank) is not None:
            return False
        last = postings.latest_for(offer_id, run_key, rank)
        if last is None:
            return True
        retry_before = observability.format_timestamp(self._now() - RETRY_AFTER)
        return last.read.status is ReadStatus.UNREACHABLE and last.read_at < retry_before

    def read_rank(
        self, run: CareersRun, employer: Employer, attempt: ResolutionAttempt, rank: int
    ) -> StoredPostingRead | None:
        """Read the attempt's candidate ``rank`` through ``run``, append the read and emit it.

        The overnight run reads rank 1; a rejection reads the next ones (story 8.4b).

        Returns:
            The stored read; ``None`` when reading is not wired or the attempt has no such
            candidate: nothing is fetched then.
        """
        reading = self._reading()
        candidate = next((c for c in attempt.candidates if c.rank == rank), None)
        if reading is None or candidate is None:
            return None
        postings, read_posting = reading
        read = read_posting(run, employer, candidate)
        stored = postings.add(attempt.offer_id, attempt.run_key, candidate.rank, read)
        self._observe_detail(employer, read, attempt.run_key)
        observability.emit(
            POSTING_READ_EVENT,
            component=Component.CAREERS,
            offer_id=attempt.offer_id,
            run_key=attempt.run_key,
            status=read.status.value,
            payload={
                "employer": employer.name[:MAX_PAYLOAD_TEXT],
                "host": (host_of(candidate.url) or UNKNOWN_HOST)[:MAX_PAYLOAD_TEXT],
                "rank": candidate.rank,
                "description_length": read.description_length,
                **({"description_hash": short_hash(read.description)} if read.description else {}),
                **({"cause": read.cause[:MAX_PAYLOAD_TEXT]} if read.cause else {}),
            },
        )
        return stored

    def _run_key(self, offer: Offer, input_hash: str, base: str) -> str | None:
        """The base run key; a retry key after an old ``employer_unreachable`` latest attempt.

        Such an attempt never short-circuits a later run once ``RETRY_AFTER`` has passed: its
        retry chains a suffix on it. Before that, whatever asks (the sweep or the Scorer's
        hand-over), the answer is ``None``: no fetch, no row.
        """
        latest = self._resolutions.latest_for_offer(offer.id)
        if (
            latest is None
            or latest.input_hash != input_hash
            or latest.status is not ResolutionStatus.EMPLOYER_UNREACHABLE
        ):
            return base
        retry_before = observability.format_timestamp(self._now() - RETRY_AFTER)
        if latest.created_at >= retry_before:
            return None
        return retry_run_key(base, latest.run_key)

    def _read(self, run: CareersRun, employer: Employer, title: str, run_key: str) -> IndexResult:
        """The employer's index; a Workday one merged with its search for ``title`` when ``ok``.

        Each read's health is recorded. A Workday search that is not ``ok`` (unreachable,
        unparseable, empty) is set aside: the sitemaps' result is used alone.
        """
        index = self._index(run, employer)
        source = HealthSource.BOARD if employer.kind in BOARD_KINDS else HealthSource.SITEMAP
        self._observe(employer, source, health_of(index), run_key)
        if index.status is IndexStatus.OK:
            self._clear_detail(employer, run_key)
        if employer.kind is not AtsKind.WORKDAY:
            return index
        search = self._search(run, employer, title)
        self._observe(employer, HealthSource.CXS, health_of(search), run_key)
        if search.status is not IndexStatus.OK:
            return index
        return merge_index_results(employer.name, (index, search))

    def _observe(
        self, employer: Employer, source: HealthSource, health: Health | None, run_key: str
    ) -> None:
        """Append what a read says about ``source``; emit a streak opened or closed.

        Nothing is appended without a health store, or for a read that says nothing
        (``unreachable``). A store failure is emitted and the resolution goes on.
        """
        if self._health is None or health is None:
            return
        status, cause = health
        observation = HealthObservation(employer.name, source, status, cause, run_key)
        try:
            change = self._health.add(observation)
        except StoreError as err:
            self._health_failed(employer, source, run_key, err)
            return
        payload: dict[str, str] = {
            "employer": employer.name[:MAX_PAYLOAD_TEXT],
            "source": source.value,
        }
        if change.opened:
            observability.emit(
                DEGRADED_EVENT,
                component=Component.CAREERS,
                level="warning",
                run_key=run_key,
                status=status.value,
                payload={**payload, "cause": (cause or "")[:MAX_PAYLOAD_TEXT]},
            )
        if change.recovered_since is not None:
            observability.emit(
                RECOVERED_EVENT,
                component=Component.CAREERS,
                run_key=run_key,
                status=status.value,
                payload={**payload, "since": change.recovered_since},
            )

    @staticmethod
    def _health_failed(
        employer: Employer, source: HealthSource, run_key: str, err: StoreError
    ) -> None:
        observability.emit(
            HEALTH_FAILED_EVENT,
            component=Component.CAREERS,
            level="error",
            run_key=run_key,
            status="failed",
            payload={
                "employer": employer.name[:MAX_PAYLOAD_TEXT],
                "source": source.value,
                **observability.describe_error(err),
            },
        )

    def _observe_detail(self, employer: Employer, read: PostingRead, run_key: str) -> None:
        """Count an ``unparseable`` read; ``degraded`` from the second distinct posting on."""
        health = detail_health(read.status, read.cause)
        if health is None:
            return
        if health[0] is HealthStatus.OK:
            self._set_unparseable(employer.name, frozenset())
            self._observe(employer, HealthSource.DETAIL, health, run_key)
            return
        with self._detail_lock:
            seen = self._unparseable.get(employer.name, frozenset()) | {read.url}
            self._unparseable = MappingProxyType({**self._unparseable, employer.name: seen})
        if len(seen) >= DETAIL_STREAK:
            degraded = (HealthStatus.DEGRADED, POSTING_UNPARSEABLE)
            self._observe(employer, HealthSource.DETAIL, degraded, run_key)

    def _set_unparseable(self, employer: str, seen: frozenset[str]) -> None:
        with self._detail_lock:
            self._unparseable = MappingProxyType({**self._unparseable, employer: seen})

    def _clear_detail(self, employer: Employer, run_key: str) -> None:
        """An ``ok`` index read clears the employer's detail alarm: a recorded degraded streak.

        The pending count of ``unparseable`` postings is kept: only an ``ok`` posting read
        resets it. While that count is at :data:`DETAIL_STREAK` or more the detail reader is
        still known broken, so nothing is cleared: one quiet streak lasts until an ``ok``
        posting read (after a restart, the count is gone and the alarm is cleared).
        """
        with self._detail_lock:
            broken = len(self._unparseable.get(employer.name, frozenset())) >= DETAIL_STREAK
        if self._health is None or broken:
            return
        try:
            latest = self._health.latest_status(employer.name, HealthSource.DETAIL)
        except StoreError as err:
            self._health_failed(employer, HealthSource.DETAIL, run_key, err)
            return
        if latest is HealthStatus.DEGRADED:
            self._observe(employer, HealthSource.DETAIL, (HealthStatus.OK, None), run_key)


class ResolutionWorker:
    """A FIFO queue of Offers to resolve, the store sweep that refills it, and its one thread."""

    def __init__(  # noqa: PLR0913 - the worker's whole wiring, bound once
        self,
        resolve: Resolver,
        registry: RegistryLike,
        *,
        threshold: int,
        offers: OfferRepository | None = None,
        resolutions: ResolutionRepository | None = None,
        queue_poll_s: float = QUEUE_POLL_S,
        sweep_s: float = SWEEP_S,
        clock: Monotonic = time.monotonic,
        now: WallClock = _utc_now,
        probe: Callable[[Callable[[], bool]], object] | None = None,
        probe_check_s: float = PROBE_CHECK_S,
    ) -> None:
        """Wire the worker.

        Args:
            resolve: Resolves one Offer (the stage's ``run``).
            registry: The employer registry, or what reads it now, to refuse an Offer no alias
                matches.
            threshold: The Score at or above which an Offer is resolved.
            offers: The Offer store, to read the Offers a sweep finds; with ``resolutions``,
                without which the worker never sweeps.
            resolutions: The attempts, asked which Offers are due.
            queue_poll_s: How long to wait for a queued Offer before looking at ``stop``.
            sweep_s: How often the loop sweeps the store, in seconds.
            clock: A monotonic clock, in seconds; it times the sweeps.
            now: The timezone-aware wall clock, for the retry delay.
            probe: The board probe (story 8.6a), given what says the worker is stopping; run
                only once a sweep succeeded and left the queue empty, so it always comes after
                the declared reads; without it, nothing is probed.
            probe_check_s: How long, at least, between two asks to the probe, in seconds.
        """
        self._probe = probe
        self._probe_check_s = probe_check_s
        self._last_probe: float | None = None
        self._sweep_ok = False
        self._probe_thread: threading.Thread | None = None
        self._resolve = resolve
        self._registry = registry
        self._threshold = threshold
        self._offers = offers
        self._resolutions = resolutions
        self._queue_poll_s = queue_poll_s
        self._sweep_s = sweep_s
        self._clock = clock
        self._now = now
        self._last_sweep = clock()
        self._queue: queue.Queue[Offer] = queue.Queue()
        self._busy = threading.Event()
        self._lock = threading.Lock()
        self._waiting: frozenset[UUID] = frozenset()
        self._failures: Mapping[UUID, int] = MappingProxyType({})
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def enqueue_if_eligible(self, offer: Offer, score: ScoreResult[OfferScore]) -> bool:
        """Queue ``offer`` when its company is declared and it is worth reading.

        Worth reading: its Score reaches the threshold, or it has too little text to score
        (quick fix QF-2), whatever the result says; the re-score on hydration then scores the
        text the read brought. The dream flag plays no part. An Offer already waiting is not
        queued twice.

        Returns:
            Whether it was queued.
        """
        artifact = score.artifact
        scored_enough = (
            score.status == "ok" and artifact is not None and artifact.score >= self._threshold
        )
        if not scored_enough and not has_insufficient_text(offer):
            return False
        return self._put(offer)

    def enqueue_due(self, only: Callable[[str], bool] | None = None) -> int:
        """Queue every Offer the store says is due whose company is declared; never raises.

        Args:
            only: Narrows the sweep to the companies it accepts (an employer just declared,
                story 8.6a); every declared company by default.

        Returns:
            How many Offers were queued; 0 without a store or on a failure (emitted).
        """
        self._last_sweep = self._clock()
        if self._offers is None or self._resolutions is None:
            self._sweep_ok = False
            return 0
        retry_before = observability.format_timestamp(self._now() - RETRY_AFTER)
        try:
            registry = registry_now(self._registry)  # one read of the registry per sweep
            due = self._resolutions.due(
                self._threshold,
                retry_before,
                lambda c: registry.employer_for(c) is not None and (only is None or only(c)),
            )
        except Exception as err:  # reported by type name; the loop must go on
            self._sweep_ok = False
            self._sweep_failed(None, err)
            return 0
        self._sweep_ok = True
        offers = self._offers
        return sum(1 for offer_id in due if self._put_stored(offers, offer_id, registry))

    def _put_stored(
        self, offers: OfferRepository, offer_id: UUID, registry: EmployerRegistry
    ) -> bool:
        """Read one due Offer and queue it; a failure is emitted and the sweep goes on."""
        try:
            offer = offers.get(offer_id)
        except Exception as err:  # one unreadable Offer must not end the sweep
            self._sweep_failed(offer_id, err)
            return False
        return offer is not None and self._put(offer, registry)

    @staticmethod
    def _sweep_failed(offer_id: UUID | None, err: BaseException) -> None:
        observability.emit(
            SWEEP_FAILED_EVENT,
            component=Component.CAREERS,
            level="error",
            offer_id=offer_id,
            status="failed",
            payload=observability.describe_error(err),
        )

    def sweep(self) -> int:
        """Sweep the store if ``sweep_s`` has passed since the last sweep.

        Returns:
            How many Offers were queued; 0 when no sweep was due.
        """
        if self._clock() - self._last_sweep < self._sweep_s:
            return 0
        return self.enqueue_due()

    def start(self) -> None:
        """Sweep the store, then start the thread; a running thread is left alone."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self.enqueue_due()
        thread = threading.Thread(target=self._loop, name="propulse-resolver", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self, timeout_s: float = STOP_TIMEOUT_S) -> None:
        """End the thread after its current Offer, and the probe after its current try.

        Waits up to ``timeout_s`` for each; never raises.
        """
        thread, self._thread = self._thread, None
        prober, self._probe_thread = self._probe_thread, None
        self._stop.set()
        for running in (thread, prober):
            if running is not None:
                running.join(timeout_s)
        if any(running is not None and running.is_alive() for running in (thread, prober)):
            observability.emit(
                STOP_TIMEOUT_EVENT,
                component=Component.CAREERS,
                level="warning",
                status="still_running",
                payload={"timeout_s": timeout_s},
            )

    def pending(self) -> int:
        """How many Offers are queued, plus the one the loop resolves now (story 9.4's settle)."""
        return self._queue.qsize() + (1 if self._busy.is_set() else 0)

    def run_pending(self) -> int:
        """Resolve every queued Offer in this thread, until the queue is empty; for tests.

        Returns:
            How many Offers were taken from the queue.
        """
        done = 0
        while True:
            try:
                offer = self._queue.get_nowait()
            except queue.Empty:
                return done
            self._process(offer)
            done += 1

    def _put(self, offer: Offer, registry: EmployerRegistry | None = None) -> bool:
        if offer.hydration == "driven":  # its posting is chosen (story 9.3): nothing to find
            return False
        declared = registry_now(self._registry) if registry is None else registry
        if declared.employer_for(offer.company) is None:
            return False
        with self._lock:
            if offer.id in self._waiting or self._failures.get(offer.id, 0) >= MAX_FAILURES:
                return False
            self._waiting = self._waiting | {offer.id}
        self._queue.put(offer)
        return True

    def probe_if_due(self, *, background: bool = True) -> bool:
        """Start the board probe when it may run; never raise.

        It may run once the latest sweep succeeded and left the queue empty, no probe is
        running, and ``probe_check_s`` has passed since it was last started (the first idle
        moment after a start may). It runs in a thread of its own, so the queue is never kept
        waiting, and is told to stop when the worker stops; ``background=False`` runs it here,
        for tests. A probe that raises is emitted as ``careers.probe_failed``, by type name.

        Returns:
            Whether the probe was started.
        """
        probe = self._probe
        if probe is None or not self._sweep_ok or not self._queue.empty():
            return False
        if self._probe_thread is not None and self._probe_thread.is_alive():
            return False
        last = self._last_probe
        if last is not None and self._clock() - last < self._probe_check_s:
            return False
        self._last_probe = self._clock()
        if not background:
            self._run_probe(probe)
            return True
        thread = threading.Thread(
            target=self._run_probe, args=(probe,), name="propulse-probe", daemon=True
        )
        self._probe_thread = thread
        thread.start()
        return True

    def _run_probe(self, probe: Callable[[Callable[[], bool]], object]) -> None:
        try:
            probe(self._stop.is_set)
        except Exception as err:  # the worker must outlive the probe
            observability.emit(
                PROBE_FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                status="failed",
                payload=observability.describe_error(err),
            )

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                offer = self._queue.get(timeout=self._queue_poll_s)
            except queue.Empty:
                self.sweep()
                self.probe_if_due()
                continue
            self._busy.set()
            try:
                self._process(offer)
            finally:
                self._busy.clear()

    def _process(self, offer: Offer) -> None:
        with self._lock:
            self._waiting = self._waiting - {offer.id}
        try:
            self._resolve(offer)
        except Exception as err:  # the worker must outlive any one Offer
            observability.emit(
                FAILED_EVENT,
                component=Component.CAREERS,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            self._count_failure(offer.id)
            return
        with self._lock:
            self._failures = MappingProxyType(
                {k: v for k, v in self._failures.items() if k != offer.id}
            )

    def _count_failure(self, offer_id: UUID) -> None:
        """Count a raising resolve; the :data:`MAX_FAILURES`-th parks the Offer, emitted once."""
        with self._lock:
            count = self._failures.get(offer_id, 0) + 1
            self._failures = MappingProxyType({**self._failures, offer_id: count})
        if count == MAX_FAILURES:
            observability.emit(
                PARKED_EVENT,
                component=Component.CAREERS,
                level="warning",
                offer_id=offer_id,
                status="parked",
                payload={"failures": count},
            )
