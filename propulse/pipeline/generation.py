"""Generation is a job (story 3.7): started at once, followed live, surviving a restart.

:meth:`GenerationService.start` checks the preconditions (the Offer is found, hydrated, scored,
and a CV is imported) before any job exists, then returns the Offer's job at once: a new
``queued`` one, or the one already in flight. :meth:`GenerationService.start_auto` queues an
unforced ``full`` job the scheduled run asks for (story 9.4), with actor ``system`` and trigger
``auto``. :class:`GenerationWorker` is the one in-process thread that runs jobs one at a
time, Bruno's before any queued automatic one (:class:`~propulse.pipeline.job_queue.JobQueue`);
:class:`JobRunner` runs a job's fixed, ordered stages of its scope one at a time
(:func:`~propulse.domain.jobs.stages_of`, story 9.2): a ``full`` job runs the CV adaptation then
the answers; an ``answers`` job runs only the answers-only stage, which drafts the new or changed
questions against the stored adaptation and never calls the CV adapter. Either scope joins the
job already in flight for its Offer.

For each stage the runner commits a ``running`` event (``Adapting CV for Offer #12``), the stage's
progress lines as ``running`` events, then its terminal event (``ok``, ``degraded`` or ``failed``).
The stages are the CV adaptation, then the drafted answers (story 3.8), which run only once the
adaptation ended ``ok``. The terminal event of the last stage, or of a stage that did not end
``ok``, commits together with the job's ``finished`` status, its result and its reason (the CV
adaptation's: a drafting failure never hides an adapted CV; an ``answers`` job's are its only
stage's), and the summary each stage that ran set
its counts in, the answers stage's result and reason included. The runner is the only place an
exception becomes a :class:`StageResult`: ``failed``, its reason naming the exception's type only.
Every annotation is clipped to the store's limit. When an event or the finish cannot be committed,
the runner tries once to finish the job ``failed`` with the error's type name; when that fails too,
the job stays in flight, and the next request for its Offer queues it again. Events are committed
before anything can read them, so a stream replays exactly what was stored.

While the gate is red, the worker holds its job, after one ``running`` event ``Waiting for the
models`` per hold. Once the worker is stopping, the runner finishes no job: a stage cut short
by the shutdown leaves its job in flight, to resume at the next boot.

At boot, :meth:`GenerationWorker.start` requeues every job still ``queued`` or ``running``,
each after a ``running`` event ``Resumed after a restart``; a resumed job keeps its ``force``
and its priority (an automatic one stays behind Bruno's),
and an unforced one gets an adaptation already stored back from the run-key cache without a
model call.

Entries (``job.started``, ``job.finished``, ``job.interrupted``, ``job.resumed``,
``job.worker_failed``, ``job.progress_failed``, ``job.worker_stop_timeout``) are the
``generator`` component's; they carry ids, statuses and error types only. No event and no entry
carries CV text, Offer text, a claim or a keyword.
"""

import queue
import threading
from collections.abc import Callable, Mapping
from typing import Final
from uuid import UUID

from pydantic import BaseModel

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.jobs import (
    AUTO,
    JOINED_ANNOTATION,
    RESUMED_ANNOTATION,
    RUNNING,
    STAGES,
    WAITING_ANNOTATION,
    Job,
    JobEvent,
    JobScope,
    JobSnapshot,
    JobStarted,
    JobStatus,
    JobSummary,
    NewJobEvent,
    OfferJob,
    StageName,
    clip,
    stages_of,
)
from propulse.domain.offers import Offer
from propulse.domain.scorable import text_hash
from propulse.pipeline.generation_stages import (
    NO_QUESTION_LINE,
    NO_REASON,
    STAGE_LABELS,
    STORED_SUFFIX,
    AdaptRun,
    AnswersRun,
    Progress,
    StageOutcome,
    StageRun,
    adapt_stage,
    answers_stage,
    terminal_line,
    with_result,
)
from propulse.pipeline.job_queue import JobQueue
from propulse.pipeline.results import StageResult
from propulse.ports.errors import JobNotFound, OfferHidden, OfferInputInvalid
from propulse.ports.jobs import JobRepository

STARTED_EVENT: Final = "job.started"
FINISHED_EVENT: Final = "job.finished"
INTERRUPTED_EVENT: Final = "job.interrupted"
RESUMED_EVENT: Final = "job.resumed"
WORKER_FAILED_EVENT: Final = "job.worker_failed"
PROGRESS_FAILED_EVENT: Final = "job.progress_failed"
STOP_TIMEOUT_EVENT: Final = "job.worker_stop_timeout"
JOINED_EVENT: Final = "job.joined"
FOLLOW_UP_FAILED_EVENT: Final = "job.follow_up_failed"
STOP_TIMEOUT_S: Final = 5.0
QUEUE_POLL_S: Final = 0.5
GATE_POLL_S: Final = 2.0
ANSWERS_ONLY_UNWIRED: Final = "the answers-only stage is not wired"
FORCED_ANSWERS: Final = "an answers-only job is never forced: drop force, or ask for scope=full"
CANCELLED_NOT_ADAPTED: Final = "cancelled: no adaptation was stored when it was created"

type Find = Callable[[UUID | int], Offer]
type CacheKey = Callable[[Offer], str]
type Ready = Callable[[], bool]
type Stopping = Callable[[], bool]
type Precondition = Callable[[Offer], object]

__all__ = [
    "NO_QUESTION_LINE",
    "NO_REASON",
    "STAGE_LABELS",
    "STORED_SUFFIX",
    "AdaptRun",
    "AnswersRun",
    "GenerationService",
    "GenerationWorker",
    "JobRunner",
    "Progress",
    "StageOutcome",
    "StageRun",
    "adapt_stage",
    "answers_stage",
    "terminal_line",
]


def _started(job: Job, extra: Mapping[str, str | bool]) -> None:
    """``job.started`` for a job just created, by its actor."""
    observability.emit(
        STARTED_EVENT,
        component=Component.GENERATOR,
        actor=job.actor,
        offer_id=job.offer_id,
        status="queued",
        payload={"job_id": str(job.id), "force": job.force, "scope": job.scope, **extra},
    )


def _always() -> bool:
    return True


def _never() -> bool:
    return False


def _report(event: str, job_id: UUID | None, error: BaseException) -> None:
    observability.emit(
        event,
        component=Component.GENERATOR,
        level="error",
        status="failed",
        payload=({} if job_id is None else {"job_id": str(job_id)})
        | observability.describe_error(error),
    )


class JobRunner:
    """Runs one job's stages in order; the only place an exception becomes a result."""

    def __init__(
        self,
        jobs: JobRepository,
        find: Find,
        stages: Mapping[StageName, StageRun],
        *,
        answers_only: StageRun | None = None,
    ) -> None:
        """Wire the runner.

        Args:
            jobs: The jobs and their events.
            find: One Offer by id or number; raises ``OfferNotFound``.
            stages: Each stage of :data:`STAGES`, by name: a ``full`` job's.
            answers_only: The only stage of an ``answers`` job (story 9.2); without it, such a
                job ends ``failed``.

        Raises:
            ValueError: A stage of :data:`STAGES` has no runner.
        """
        missing = [stage for stage in STAGES if stage not in stages]
        if missing:
            raise ValueError(f"no runner for stage {', '.join(missing)}")
        self._jobs = jobs
        self._find = find
        self._stages = stages
        self._answers_only = answers_only

    def run(self, job: Job, stopping: Stopping = _never) -> None:
        """Run every stage of ``job``'s scope, stopping at the first that does not end ``ok``.

        Nothing raises: a write that fails is reported, then the job is finished ``failed``
        once; when even that fails, the job stays in flight. Once ``stopping`` holds, no job is
        finished: it stays in flight, to resume at the next boot.

        Args:
            job: The job, in flight.
            stopping: Whether the worker is stopping.
        """
        summary = JobSummary()
        adapted: StageResult[BaseModel] | None = None
        stages = stages_of(job.scope)
        for index, stage in enumerate(stages):
            if stopping():
                self._interrupted(job, stage)
                return
            start, _, _ = STAGE_LABELS[stage]
            try:
                self._jobs.append(
                    job.id,
                    NewJobEvent(
                        stage=stage, status=RUNNING, annotation=clip(start.format(n=job.display_no))
                    ),
                    status=JobStatus.RUNNING,
                )
            except Exception as err:  # the job is finished failed, or left for a requeue
                self._write_failed(job, stage, err)
                return
            outcome = self._run_stage(job, stage)
            if stopping():  # the shutdown may have cut the stage short: no verdict
                self._interrupted(job, stage)
                return
            summary = summary.merged(with_result(stage, outcome))
            adapted = outcome.result if adapted is None else adapted
            last = outcome.result.status != "ok" or index == len(stages) - 1
            ended = self._end_stage(job, stage, outcome, summary, adapted, last=last)
            if not ended or last:
                return

    def _end_stage(
        self,
        job: Job,
        stage: StageName,
        outcome: StageOutcome,
        summary: JobSummary,
        adapted: StageResult[BaseModel],
        *,
        last: bool,
    ) -> bool:
        """Commit the stage's terminal event, finishing the job with ``summary`` when ``last``.

        The job's result and reason are its first stage's (``adapted``): the CV adaptation's
        for a ``full`` job; how a later stage ended is in ``summary``.

        Returns:
            Whether it was committed; when not, the job was finished ``failed`` or left in flight.
        """
        result = outcome.result
        try:
            line = terminal_line(stage, job.display_no, result)
            event = NewJobEvent(
                stage=stage,
                status=result.status,
                annotation=clip(outcome.done_line) if outcome.done_line else line,
            )
            if not last:
                self._jobs.append(job.id, event)
                return True
            self._jobs.finish(
                job.id,
                event,
                result=adapted.status,
                reason=adapted.reason,
                summary=summary,
            )
        except Exception as err:  # the job is finished failed, or left for a requeue
            self._write_failed(job, stage, err)
            return False
        self._emit_finished(job, stage, adapted)
        return True

    def _write_failed(self, job: Job, stage: StageName, error: Exception) -> None:
        """A write failed: report it, then try once to finish the job ``failed``, by type name."""
        _report(WORKER_FAILED_EVENT, job.id, error)
        reason = type(error).__name__
        failed = StageResult[BaseModel](status="failed", reason=reason)
        try:
            self._jobs.finish(
                job.id,
                NewJobEvent(
                    stage=stage,
                    status="failed",
                    annotation=terminal_line(stage, job.display_no, failed),
                ),
                result="failed",
                reason=reason,
                summary=JobSummary(),
            )
        except Exception as err:  # left in flight: the next request for its Offer requeues it
            _report(WORKER_FAILED_EVENT, job.id, err)
            return
        self._emit_finished(job, stage, failed)

    @staticmethod
    def _emit_finished(job: Job, stage: StageName, result: StageResult[BaseModel]) -> None:
        observability.emit(
            FINISHED_EVENT,
            component=Component.GENERATOR,
            level="info" if result.status == "ok" else "warning",
            offer_id=job.offer_id,
            run_key=result.run_key,
            status=result.status,
            duration_ms=result.duration_ms,
            payload={"job_id": str(job.id), "stage": stage},
        )

    @staticmethod
    def _interrupted(job: Job, stage: StageName) -> None:
        observability.emit(
            INTERRUPTED_EVENT,
            component=Component.GENERATOR,
            level="warning",
            offer_id=job.offer_id,
            status="in_flight",
            payload={"job_id": str(job.id), "stage": stage},
        )

    def _run_stage(self, job: Job, stage: StageName) -> StageOutcome:
        """Run one stage; any exception becomes ``failed``, its reason the type name only."""
        try:
            offer = self._find(job.offer_id)
            return self._runner_of(job, stage)(offer, job.force, self._progress(job.id, stage))
        except Exception as err:  # the runner is where an exception becomes a result
            return StageOutcome(
                StageResult[BaseModel](status="failed", reason=type(err).__name__), JobSummary()
            )

    def _runner_of(self, job: Job, stage: StageName) -> StageRun:
        """The runner of ``stage`` for ``job``'s scope.

        Raises:
            RuntimeError: An ``answers`` job, with no answers-only stage wired.
        """
        if job.scope == "full":
            return self._stages[stage]
        if self._answers_only is None:
            raise RuntimeError(ANSWERS_ONLY_UNWIRED)
        return self._answers_only

    def _progress(self, job_id: UUID, stage: StageName) -> Progress:
        """A progress line becomes a committed ``running`` event; a failure is only reported."""

        def publish(line: str) -> None:
            try:
                event = NewJobEvent(stage=stage, status=RUNNING, annotation=clip(line))
                self._jobs.append(job_id, event)
            except Exception as err:  # a lost progress line must not fail the stage
                _report(PROGRESS_FAILED_EVENT, job_id, err)

        return publish


class GenerationWorker:
    """A queue of job ids, Bruno's first, and the one thread that runs them."""

    def __init__(
        self,
        runner: JobRunner,
        jobs: JobRepository,
        *,
        queue_poll_s: float = QUEUE_POLL_S,
        gate_poll_s: float = GATE_POLL_S,
    ) -> None:
        """Wire the worker.

        Args:
            runner: Runs one job's stages.
            jobs: The jobs, to read each queued one and the unfinished ones at start.
            queue_poll_s: How long to wait for a queued job before looking at ``stop``.
            gate_poll_s: How long to wait between two looks at a red gate, in seconds.
        """
        self._runner = runner
        self._jobs = jobs
        self._queue_poll_s = queue_poll_s
        self._gate_poll_s = gate_poll_s
        self._queue = JobQueue()
        self._stop = threading.Event()
        self._ready: Ready = _always
        self._thread: threading.Thread | None = None
        self._finished: Callable[[Job], None] | None = None

    def when_finished(self, call: Callable[[Job], None]) -> None:
        """Call ``call`` with each job the worker ran to its end (story 9.4's follow-up)."""
        self._finished = call

    def start(self, ready: Ready = _always) -> None:
        """Requeue the jobs a restart interrupted, then start the thread.

        Args:
            ready: Whether the models may be called; a held job waits while they may not.

        Raises:
            RuntimeError: The previous thread is still running; nothing was started.
        """
        if self._thread is not None and self._thread.is_alive():
            raise RuntimeError("the generation worker is still running: stop it first")
        self._ready = ready
        self._stop.clear()
        self.resume()
        thread = threading.Thread(target=self._loop, name="propulse-generator", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self, timeout_s: float = STOP_TIMEOUT_S) -> None:
        """End the thread after its current job; wait up to ``timeout_s``; never raises.

        The queue is emptied: every job still in flight is requeued by the next ``start``. A
        thread that outlives the wait is reported, and ``start`` refuses until it ends.
        """
        thread = self._thread
        self._stop.set()
        self._queue.clear()
        if thread is None:
            return
        thread.join(timeout_s)
        if not thread.is_alive():
            self._thread = None
        else:
            observability.emit(
                STOP_TIMEOUT_EVENT,
                component=Component.GENERATOR,
                level="warning",
                status="still_running",
                payload={"timeout_s": timeout_s},
            )

    def resume(self) -> int:
        """Requeue every job still ``queued`` or ``running``, each after a ``Resumed`` event.

        Returns:
            How many jobs were requeued; a failure is reported, never raised.
        """
        try:
            unfinished = self._jobs.unfinished()
        except Exception as err:  # reported by type name; the boot must go on
            _report(WORKER_FAILED_EVENT, None, err)
            return 0
        resumed = 0
        for job in unfinished:
            try:
                last = self._jobs.events_after(job.id, 0)
                stage = last[-1].stage if last else stages_of(job.scope)[0]
                self._jobs.requeue(
                    job.id, NewJobEvent(stage=stage, status=RUNNING, annotation=RESUMED_ANNOTATION)
                )
            except Exception as err:  # one job must not stop the others
                _report(WORKER_FAILED_EVENT, job.id, err)
                continue
            observability.emit(
                RESUMED_EVENT,
                component=Component.GENERATOR,
                offer_id=job.offer_id,
                status="queued",
                payload={"job_id": str(job.id)},
            )
            self.enqueue(job.id, automatic=job.automatic)
            resumed += 1
        return resumed

    def enqueue(self, job_id: UUID, *, automatic: bool = False) -> None:
        """Queue ``job_id``, behind Bruno's jobs when ``automatic``; never raises.

        A job already waiting is not queued twice; queued again by Bruno, an automatic job
        moves ahead of the other automatic ones.
        """
        self._queue.put(job_id, automatic=automatic)

    def run_pending(self) -> int:
        """Run every queued job in this thread, until the queue is empty; for tests.

        Returns:
            How many jobs were taken from the queue.
        """
        done = 0
        while True:
            try:
                job_id = self._queue.get()
            except queue.Empty:
                return done
            self._process(job_id)
            done += 1

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                job_id = self._queue.get(timeout=self._queue_poll_s)
            except queue.Empty:
                continue
            if not self._gate_green():
                self._waiting_for_models(job_id)
                while not self._stop.is_set() and not self._gate_green():
                    self._stop.wait(self._gate_poll_s)
            if self._stop.is_set():  # stopped while waiting: the job resumes at the next boot
                return
            self._process(job_id)

    def _waiting_for_models(self, job_id: UUID) -> None:
        """One ``Waiting for the models`` event for a job held by a red gate; never raises.

        The event names the first stage of the job's scope.
        """
        try:
            job = self._jobs.get(job_id)
            stage = STAGES[0] if job is None else stages_of(job.scope)[0]
        except Exception as err:  # unreadable: the line still goes, under the first stage
            _report(PROGRESS_FAILED_EVENT, job_id, err)
            stage = STAGES[0]
        try:
            event = NewJobEvent(stage=stage, status=RUNNING, annotation=WAITING_ANNOTATION)
            self._jobs.append(job_id, event)
        except Exception as err:  # a lost line must not stop the worker
            _report(PROGRESS_FAILED_EVENT, job_id, err)

    def _gate_green(self) -> bool:
        try:
            return self._ready()
        except Exception:  # a failing check is a red gate; the gate reports its own failures
            return False

    def _process(self, job_id: UUID) -> None:
        try:
            job = self._jobs.get(job_id)
            if job is None or not job.in_flight:
                return
            self._runner.run(job, self._stop.is_set)
            ended = self._jobs.get(job_id)
            if self._finished is not None and ended is not None and not ended.in_flight:
                self._finished(ended)
        except Exception as err:  # the worker must outlive any one job
            _report(WORKER_FAILED_EVENT, job_id, err)


class GenerationService:
    """Starts generation jobs and reads them back, for the API."""

    def __init__(
        self,
        find: Find,
        cache_key: CacheKey,
        jobs: JobRepository,
        worker: GenerationWorker,
        *,
        answers_ready: Precondition | None = None,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            cache_key: The adapt stage's ``cache_key(offer)``, which raises its precondition
                errors (``OfferNotHydrated``, ``OfferNotScored``, ``NoCvImported``) before any
                job exists.
            jobs: The jobs and their events.
            worker: Runs the jobs.
            answers_ready: The answers stage's ``cache_key(offer)``, which raises
                ``NotAdapted`` without a stored adaptation: an ``answers`` job's extra
                precondition (story 9.2); not checked when absent.
        """
        self._find = find
        self._cache_key = cache_key
        self._jobs = jobs
        self._worker = worker
        self._answers_ready = answers_ready
        self._after: dict[UUID, tuple[bool, JobScope]] = {}
        """Bruno's requests that differ from the automatic job he joined (9.4), in memory."""
        self._after_lock = threading.Lock()
        register = getattr(worker, "when_finished", None)  # a stand-in worker may lack it
        if register is not None:
            register(self._follow_up)

    def start(
        self, ref: UUID | int, *, force: bool = False, scope: JobScope = "full"
    ) -> JobStarted:
        """Start a job of ``scope`` for the Offer ``ref``, or answer the one already in flight.

        A job of either scope in flight for the Offer is answered (AD-21), whatever was asked;
        ``job.started`` records the scope of a job created.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferHidden: It is hidden as digest chrome; no job exists.
            OfferNotHydrated: Its full text is missing; no job exists.
            OfferNotScored: It has no Score; no job exists.
            NoCvImported: No CV is imported; no job exists.
            OfferInputInvalid: ``force`` with an ``answers`` scope; no job exists.
            NotAdapted: An ``answers`` job, no job in flight, and no adaptation stored; no job
                is queued (one the check raced is finished ``failed`` at once).
            StoreError: The store could not be read or written.
        """
        if force and scope == "answers":
            raise OfferInputInvalid("force", FORCED_ANSWERS)
        offer = self._find(ref)
        if offer.is_hidden:  # quick fix QF-1: shown again first
            raise OfferHidden(offer.display_no)
        self._cache_key(offer)  # the preconditions, before a job exists
        ready = scope == "answers" and self._answers_ready is not None
        if ready and not self._in_flight(offer):
            self._ready(offer)  # a job in flight is answered, whatever it will draft
        job, created = self._jobs.start(
            offer.id, offer.display_no, force=force, scope=scope, text_hash=text_hash(offer)
        )
        if created and ready:
            self._still_ready(offer, job)
        if created:
            _started(job, {})
        joined = not created and job.automatic
        after = joined and (force or scope != job.scope)
        if joined:
            job = self._join(job, force=force, scope=scope, after=after)
        self._worker.enqueue(job.id)  # a job in flight is queued again, ahead (9.4)
        return JobStarted(
            job_id=job.id,
            created=created,
            display_no=offer.display_no,
            force_ignored=force and not job.force and not after,
            joined=joined,
            queued_after=after,
            scope=job.scope,
        )

    def start_auto(self, offer: Offer, *, reason: str) -> bool:
        """Queue an unforced ``full`` job for ``offer``, started by the scheduled run (story 9.4).

        The job is the ``system``'s, trigger ``auto``, its text's hash recorded; it waits behind
        Bruno's jobs. ``job.started`` names its actor, trigger and ``reason``. When a job of the
        Offer is in flight, nothing is created and nothing is queued again.

        Returns:
            Whether a job was created.

        Raises:
            OfferNotHydrated: Its full text is missing; no job exists.
            OfferNotScored: It has no current Score; no job exists.
            NoCvImported: No CV is imported; no job exists.
            StoreError: The store could not be read or written.
        """
        self._cache_key(offer)  # the preconditions, before a job exists
        job, created = self._jobs.start(
            offer.id,
            offer.display_no,
            force=False,
            actor="system",
            trigger=AUTO,
            text_hash=text_hash(offer),
        )
        if created:
            _started(job, {"trigger": AUTO, "reason": reason})
            self._worker.enqueue(job.id, automatic=True)
        return created

    def _join(self, job: Job, *, force: bool, scope: JobScope, after: bool) -> Job:
        """Bruno joins an automatic job in flight: it is his from now on (story 9.4).

        A ``running`` event and a ``job.joined`` entry record it; a request that differs from
        the job (``force``, or another scope) is kept to run right after it ends.

        Raises:
            StoreError: The join could not be stored.
        """
        stage = stages_of(job.scope)[0]
        joined = self._jobs.join(
            job.id, NewJobEvent(stage=stage, status=RUNNING, annotation=JOINED_ANNOTATION)
        )
        if after:
            with self._after_lock:
                self._after = {**self._after, job.offer_id: (force, scope)}
        observability.emit(
            JOINED_EVENT,
            component=Component.GENERATOR,
            actor="bruno",
            offer_id=job.offer_id,
            status="joined",
            payload={"job_id": str(job.id), "queued_after": after, "force": force, "scope": scope},
        )
        return joined

    def _follow_up(self, job: Job) -> None:
        """Start the request Bruno made while ``job`` ran, now that it ended; never raises."""
        with self._after_lock:
            asked = self._after.get(job.offer_id)
            self._after = {k: v for k, v in self._after.items() if k != job.offer_id}
        if asked is None:
            return
        force, scope = asked
        try:
            self.start(job.offer_id, force=force, scope=scope)
        except Exception as err:  # his click can be repeated; the Brief shows the latest job
            _report(FOLLOW_UP_FAILED_EVENT, job.id, err)

    def _ready(self, offer: Offer) -> None:
        """An answers job's precondition: an adaptation is stored.

        Raises:
            NotAdapted: None is.
        """
        if self._answers_ready is not None:
            self._answers_ready(offer)

    def _still_ready(self, offer: Offer, job: Job) -> None:
        """Check again once an answers job exists; cancel it when no adaptation is stored.

        The check before the start can race the store (a job in flight that ended, the
        adaptation's key moving): no answers job is left queued without an adaptation.

        Raises:
            NotAdapted: The adaptation is gone; the job was finished ``failed``, never run.
        """
        try:
            self._ready(offer)
        except Exception:
            failed = NewJobEvent(stage="answers", status="failed", annotation=CANCELLED_NOT_ADAPTED)
            self._jobs.finish(
                job.id,
                failed,
                result="failed",
                reason=CANCELLED_NOT_ADAPTED,
                summary=JobSummary(),
            )
            raise

    def _in_flight(self, offer: Offer) -> bool:
        """Whether a job of the Offer is queued or running.

        Raises:
            StoreError: The jobs could not be read.
        """
        latest = self._jobs.latest_for_offer(offer.id)
        return latest is not None and latest.in_flight

    def snapshot(self, job_id: UUID) -> JobSnapshot:
        """The job and every event it has, read at one moment.

        Raises:
            JobNotFound: No job has this id.
            StoreError: The store could not be read.
        """
        found = self._jobs.snapshot(job_id)
        if found is None:
            raise JobNotFound
        return found

    def job(self, job_id: UUID) -> Job:
        """The job.

        Raises:
            JobNotFound: No job has this id.
            StoreError: The store could not be read.
        """
        found = self._jobs.get(job_id)
        if found is None:
            raise JobNotFound
        return found

    def events_after(self, job_id: UUID, seq: int) -> tuple[JobEvent, ...]:
        """The job's events numbered above ``seq``, in order.

        Raises:
            StoreError: The store could not be read.
        """
        return self._jobs.events_after(job_id, seq)

    def latest_for_offer(self, offer_id: UUID) -> OfferJob | None:
        """The Offer's latest job, in its Offer-detail form, or ``None`` without one.

        Raises:
            StoreError: The store could not be read.
        """
        job = self._jobs.latest_for_offer(offer_id)
        return None if job is None else OfferJob.of(job)
