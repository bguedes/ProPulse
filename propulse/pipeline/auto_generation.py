"""Overnight, the best offers are already written (story 9.4).

:class:`AutoGeneration` queues the automatic generation jobs, only after a Watcher run: the
scheduled ones (06:00 and 18:00) and the catch-up at boot (a missed 06:00 because the machine was
off still prepares the offers once). After each, :meth:`AutoGeneration.after_run_soon` starts a
thread of its own, so the schedule is never held. It waits until the run has settled, the Scorer
and the resolution worker idle at two looks in a row (the discovery's scoring, resolution and the
re-scores they caused, an auto-confirmed Offer's included), bounded, then considers every Offer.
A run that lands while one settles sets a rerun flag: the thread considers once more after, at
most :data:`MAX_PASSES` passes, coalesced like the scheduler's own firings into one budget.
Selecting, opening, pasting or hydrating an Offer never reaches here (AD-6, AD-21); an Offer
confirmed at another moment waits for the next run.

An Offer is eligible when it is visible, hydrated (``driven`` or ``pasted``), its Score is
current for its text (:func:`~propulse.domain.scoring.current_score`, quick fix QF-2) and at or
above the threshold, and its Application, if any, is still ``identified``. Then
:func:`~propulse.domain.auto_generation.plan_auto` decides, the run's budget shared by every
pass. Each queued Offer gets an unforced ``full`` job, actor ``system``, trigger ``auto``
(:meth:`~propulse.pipeline.generation.GenerationService.start_auto`), best Score first; Bruno's
jobs still run first. :meth:`AutoGeneration.request_stop` ends the wait and the starts between
two Offers; :meth:`AutoGeneration.restart` lets the next schedule run again.

Each consideration emits one ``job.auto_queued`` entry: the counts and Offer ids queued and
skipped by reason, ``start_failed`` with the error types, ``precondition_missing`` and
``adapted_unreadable``; ``status`` ``failed`` when its reads failed. Never text. The pause the
morning list says once is computed with each run and cached between them, so the list's poll
reads no month of jobs. Nothing here freezes, copies, fills or marks anything (AD-28).
"""

import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Protocol
from uuid import UUID

from propulse import observability
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.auto_generation import (
    AutoCandidate,
    AutoPause,
    AutoPlan,
    AutoPolicy,
    cap_paused,
    job_for_text,
    pause_of,
    plan_auto,
    refused_by_cap,
    text_generated,
)
from propulse.domain.components import Component
from propulse.domain.cost import month_of
from propulse.domain.jobs import Job
from propulse.domain.offers import Offer
from propulse.domain.scorable import text_hash
from propulse.domain.scoring import OfferScore, current_score
from propulse.observability.envelope import PayloadInput
from propulse.ports.errors import NoCvImported, OfferNotHydrated, OfferNotScored
from propulse.ports.jobs import JobRepository

AUTO_QUEUED_EVENT: Final = "job.auto_queued"
TRIGGER: Final = "watcher_run"
HYDRATED: Final = frozenset({"driven", "pasted"})
SETTLE_POLL_S: Final = 2.0
SETTLE_MAX_S: Final = 3600.0
SETTLED_POLLS: Final = 2
"""Consecutive idle looks before a run counts as settled: a hand-over between two workers is
never mistaken for the end."""
MAX_PASSES: Final = 3
"""The most considerations one settle thread makes: its run, then the runs that landed meanwhile."""
JOIN_S: Final = 5.0
PRECONDITIONS: Final = (NoCvImported, OfferNotHydrated, OfferNotScored)

type ListOffers = Callable[[], Sequence[Offer]]
type CurrentScores = Callable[[Iterable[UUID]], Mapping[UUID, OfferScore]]
type ApplicationOf = Callable[[UUID], Application | None]
type Check = Callable[[Offer], bool]
type Pending = Callable[[], int]
type Clock = Callable[[], datetime]
type HostedRole = Callable[[], str | None]
type Budget = Callable[[], tuple[int, int] | None]
"""The month-to-date spend and the monthly cap, in micro-euros; ``None`` when unknown."""
type FirstScored = Callable[[Offer], str | None]


class AutoStarter(Protocol):
    """Starts one automatic job: ``GenerationService.start_auto``."""

    def start_auto(self, offer: Offer, *, reason: str) -> bool:
        """Queue an unforced automatic job for ``offer``; whether one was created."""
        ...


@dataclass(frozen=True)
class AutoSettings:
    """The feature's settings, validated where they are read.

    Attributes:
        enabled: ``PROPULSE_AUTO_GENERATE``; on by default.
        threshold: ``PROPULSE_AUTO_GENERATE_THRESHOLD``, 0 to 100; 70 by default.
        max_per_run: ``PROPULSE_AUTO_GENERATE_MAX_PER_RUN``; 10 by default.
        hosted_allowed: ``PROPULSE_AUTO_GENERATE_HOSTED=1``: hosted roles may be called, under
            the cost cap.
    """

    enabled: bool
    threshold: int
    max_per_run: int
    hosted_allowed: bool = False


@dataclass
class _Run:
    """One consideration's outcome, for its audit entry."""

    plan: AutoPlan = field(default_factory=AutoPlan)
    queued: list[UUID] = field(default_factory=list)
    already: list[UUID] = field(default_factory=list)
    start_failed: list[UUID] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    precondition: list[UUID] = field(default_factory=list)
    unreadable: list[UUID] = field(default_factory=list)
    stopped: bool = False


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _never(offer: Offer) -> bool:
    del offer
    return False


def _no_role() -> str | None:
    return None


def _no_budget() -> tuple[int, int] | None:
    return None


def _no_first(offer: Offer) -> str | None:
    del offer
    return None


class AutoGeneration:
    """Queues the automatic generation jobs after a Watcher run, under their limits."""

    def __init__(  # noqa: PLR0913 - the feature's whole wiring, bound once
        self,
        offers: ListOffers,
        scores: CurrentScores,
        applications: ApplicationOf,
        jobs: JobRepository,
        starter: AutoStarter,
        settings: AutoSettings,
        *,
        hosted_role: HostedRole = _no_role,
        budget: Budget = _no_budget,
        adapted: Check = _never,
        first_scored_at: FirstScored = _no_first,
        pending: Sequence[Pending] = (),
        clock: Clock = _utc_now,
        poll_s: float = SETTLE_POLL_S,
        max_wait_s: float = SETTLE_MAX_S,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wire the feature.

        Args:
            offers: Every visible Offer.
            scores: The latest Score of each given Offer.
            applications: An Offer's Application, or ``None``.
            jobs: The generation jobs.
            starter: Starts one automatic job.
            settings: The feature's settings.
            hosted_role: The first role the job calls that is routed to a hosted model, or
                ``None``; read with each run, never at wiring time.
            budget: The month-to-date spend and the cap, read with each run.
            adapted: Whether a current adaptation or rejection of the Offer exists; may raise
                its preconditions' errors.
            first_scored_at: When the Offer's current text was first scored, to place a job
                stored before jobs carried a text hash.
            pending: How much each background worker still holds (the Scorer, resolution).
            clock: The wall clock, timezone-aware, for the UTC month of the cap pause.
            poll_s: How long to wait between two looks at the workers, in seconds.
            max_wait_s: The longest wait for a run to settle; then it is considered anyway.
            monotonic: A monotonic clock, in seconds, for that wait.
        """
        self._offers = offers
        self._scores = scores
        self._applications = applications
        self._jobs = jobs
        self._starter = starter
        self._settings = settings
        self._hosted_role = hosted_role
        self._budget = budget
        self._adapted = adapted
        self._first_scored_at = first_scored_at
        self._pending = tuple(pending)
        self._clock = clock
        self._poll_s = poll_s
        self._max_wait_s = max_wait_s
        self._monotonic = monotonic
        self._stop = threading.Event()
        self._rerun = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pause: AutoPause | None = None
        self._paused_known = False

    # ------------------------------------------------------------------ lifecycle
    def restart(self) -> None:
        """Let runs be considered again: the schedule starts (anew)."""
        self._stop.clear()
        self._rerun.clear()

    def request_stop(self) -> None:
        """End a settling wait and the starts between two Offers; nothing more is queued."""
        self._stop.set()

    def stop(self, timeout_s: float = JOIN_S) -> None:
        """Ask the settle thread to stop, then wait for it, at most ``timeout_s``."""
        self.request_stop()
        thread = self._thread
        if thread is not None:
            thread.join(timeout_s)

    def after_run_soon(self) -> bool:
        """Start the settle thread after a Watcher run; never raises.

        A run that lands while the thread settles sets the rerun flag instead: the thread
        considers once more after its pass.

        Returns:
            Whether a thread was started.
        """
        with self._lock:
            if self._stop.is_set():
                return False
            if self._thread is not None and self._thread.is_alive():
                self._rerun.set()
                return False
            thread = threading.Thread(target=self._passes, name="propulse-auto", daemon=True)
            self._thread = thread
        thread.start()
        return True

    def after_run(self) -> AutoPlan | None:
        """One pass, in this thread: wait for the run to settle, then consider every Offer.

        Returns:
            The plan carried out; ``None`` when a stop was asked while waiting.
        """
        settled = self._wait_settled()
        if self._stop.is_set():
            return None
        return self.consider(settled=settled)

    def _passes(self) -> None:
        budget = self._settings.max_per_run
        for _ in range(MAX_PASSES):
            self._rerun.clear()
            settled = self._wait_settled()
            if self._stop.is_set():
                return
            plan = self.consider(settled=settled, budget=budget)
            budget = max(0, budget - len(plan.queued))
            if not self._rerun.is_set() or self._stop.is_set():
                return

    # ------------------------------------------------------------------ the pause
    def pause(self) -> AutoPause | None:
        """What the morning list says once about a paused feature; ``None`` when not paused.

        Computed with each run and cached between them; computed once when none ran yet. A
        failure to compute it leaves it unsaid, never raised.
        """
        with self._lock:
            if self._paused_known:
                return self._pause
        try:
            policy = self._policy(self._settings.max_per_run)
        except Exception:  # the list must render: nothing is said
            return None
        return self._remember(policy)

    def _remember(self, policy: AutoPolicy) -> AutoPause | None:
        pause = pause_of(policy)
        with self._lock:
            self._pause, self._paused_known = pause, True
        return pause

    def _policy(self, budget: int) -> AutoPolicy:
        settings = self._settings
        if not settings.enabled:
            return AutoPolicy(enabled=False)
        role = self._hosted_role()
        month = month_of(self._clock())
        since = f"{month}-01T00:00:00.000Z"
        refused = any(refused_by_cap(job) for job in self._jobs.automatic_finished_since(since))
        money = self._budget()
        spent, cap = (None, None) if money is None else money
        paused = cap_paused(
            refused=refused,
            spent=spent,
            cap=cap,
            hosted_in_use=role is not None and settings.hosted_allowed,
        )
        return AutoPolicy(
            max_per_run=budget,
            hosted_role=None if settings.hosted_allowed else role,
            cap_paused=paused,
        )

    # ------------------------------------------------------------------ one consideration
    def consider(
        self,
        offers: Sequence[Offer] | None = None,
        *,
        settled: bool = True,
        budget: int | None = None,
    ) -> AutoPlan:
        """Queue the automatic jobs of ``offers`` (every visible Offer when ``None``).

        Emits one ``job.auto_queued`` entry, ``failed`` when the store could not be read.

        Args:
            offers: The Offers to consider.
            settled: Whether the run settled before the longest wait.
            budget: The jobs this run may still queue; the settings' limit by default.

        Returns:
            The plan carried out: the Offers queued, and the skipped ones by reason.
        """
        run = _Run()
        try:
            listed = self._offers() if offers is None else offers
            candidates = self._candidates(listed, run)
            policy = self._policy(self._settings.max_per_run if budget is None else budget)
        except Exception as err:  # reported in the run's one entry; the thread goes on
            _audit(run, settled, failed=type(err).__name__)
            return AutoPlan()
        self._remember(policy)
        run.plan = plan_auto((candidate for _, candidate in candidates.values()), policy)
        for offer_id in run.plan.queued:
            if self._stop.is_set():
                run.stopped = True
                break
            self._start(candidates[offer_id][0], run)
        _audit(run, settled)
        return AutoPlan(queued=tuple(run.queued), skipped=run.plan.skipped)

    def _start(self, offer: Offer, run: _Run) -> None:
        try:
            created = self._starter.start_auto(offer, reason=TRIGGER)
        except Exception as err:  # one Offer must not stop the others
            run.start_failed.append(offer.id)
            run.errors.append(type(err).__name__)
            return
        (run.queued if created else run.already).append(offer.id)

    def _candidates(
        self, offers: Sequence[Offer], run: _Run
    ) -> dict[UUID, tuple[Offer, AutoCandidate]]:
        """The eligible Offers, each with its current Score and whether it was generated."""
        hydrated = [o for o in offers if not o.is_hidden and o.hydration in HYDRATED]
        scores = self._scores([offer.id for offer in hydrated])
        scored: list[tuple[Offer, int]] = []
        for offer in hydrated:
            score = current_score(offer, scores.get(offer.id))
            if score is not None and score.score >= self._settings.threshold:
                scored.append((offer, score.score))
        open_ = [(offer, points) for offer, points in scored if self._still_identified(offer)]
        jobs = self._jobs.jobs_for_offers([offer.id for offer, _ in open_])
        found: dict[UUID, tuple[Offer, AutoCandidate]] = {}
        for offer, points in open_:
            generated = self._generated(offer, jobs.get(offer.id, ()), run)
            if generated is not None:
                candidate = AutoCandidate(offer.id, offer.display_no, points, generated)
                found[offer.id] = (offer, candidate)
        return found

    def _generated(self, offer: Offer, jobs: Sequence[Job], run: _Run) -> bool | None:
        """Whether the Offer's text counts as generated; ``None`` leaves it out of the run."""
        current = text_hash(offer)
        legacy = any(job.text_hash is None for job in jobs)
        first = self._first_scored_at(offer) if legacy else None
        if text_generated(job for job in jobs if job_for_text(job, current, first)):
            return True
        try:
            return self._adapted(offer)
        except PRECONDITIONS:
            run.precondition.append(offer.id)
        except Exception:  # an unreadable store: left out, counted
            run.unreadable.append(offer.id)
        return None

    def _still_identified(self, offer: Offer) -> bool:
        application = self._applications(offer.id)
        return application is None or application.status is ApplicationStatus.IDENTIFIED

    def _wait_settled(self) -> bool:
        """Wait until every worker is idle at two looks in a row, bounded.

        Returns:
            Whether the run settled; ``False`` after the longest wait or a stop.
        """
        started = self._monotonic()
        idle = 0
        while not self._stop.is_set():
            idle = idle + 1 if all(pending() == 0 for pending in self._pending) else 0
            if idle >= SETTLED_POLLS:
                return True
            if self._monotonic() - started >= self._max_wait_s:
                return False
            self._stop.wait(self._poll_s)
        return False


def _ids(found: Iterable[UUID]) -> list[str | int | float | bool | None]:
    return [str(offer_id) for offer_id in found]


def _audit(run: _Run, settled: bool, *, failed: str | None = None) -> None:
    """One ``job.auto_queued`` entry: counts and Offer ids by reason, never text."""
    plan = run.plan
    buckets: dict[str, Sequence[UUID]] = {
        "queued": run.queued,
        "already_generated": (*plan.skipped["already_generated"], *run.already),
        "start_failed": run.start_failed,
        "precondition_missing": run.precondition,
        "adapted_unreadable": run.unreadable,
        **{reason: ids for reason, ids in plan.skipped.items() if reason != "already_generated"},
    }
    payload: dict[str, PayloadInput] = {"trigger": TRIGGER, "settled": settled}
    for name, ids in buckets.items():
        payload[name] = len(ids)
        payload[f"{name}_ids"] = _ids(ids)
    payload["start_errors"] = list(run.errors)
    if failed is not None:
        payload["error_type"] = failed
    status = (
        "failed"
        if failed
        else "stopped"
        if run.stopped
        else "queued"
        if run.queued
        else "none_queued"
    )
    observability.emit(
        AUTO_QUEUED_EVENT,
        component=Component.GENERATOR,
        level="error" if failed else "info",
        actor="system",
        status=status,
        payload=payload,
    )
