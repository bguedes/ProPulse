"""Story 4.3b: the Ensemble joins generation's adapt step, through every row of its matrix.

The baseline is the real ``AdaptStage`` on in-memory stores (the adaptation rig); the Ensemble is
scripted: it answers a stored run, or raises. What is checked is what every reader of the
current adaptation sees (``latest_cached`` under the baseline's cache key), the fallback
recorded for the Brief, the progress lines, the audit entries, and the job's result.
"""

from collections.abc import Callable, Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.adaptation import Adaptation, NewAdaptation
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    EnsembleAdapter,
    RunStatus,
    ensemble_run_key,
    ensemble_run_key_of,
)
from propulse.domain.ensemble_adoption import (
    EnsembleFallback,
    NewEnsembleFallback,
    adopted_run_key,
)
from propulse.domain.ensemble_record import (
    CandidateOutcome,
    CandidateRecord,
    EnsembleRecord,
)
from propulse.domain.ids import uuid7
from propulse.domain.jobs import JobStatus, StageName
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.ensemble_adoption import (
    ADOPTED_EVENT,
    BUSY_REASON,
    COST_CAP_REASON,
    FALLBACK_EVENT,
    INPUTS_CHANGED_REASON,
    NO_PROMPT_REASON,
    NOT_STORED_REASON,
    RETRY_HINT,
    STORE_REASON,
    UNAVAILABLE_REASON,
    UNLINKED_EVENT,
    WRITING_LINE,
    EnsembleAdapt,
    raised_reason,
)
from propulse.pipeline.generation import JobRunner, StageRun, adapt_stage, answers_stage
from propulse.pipeline.results import StageResult
from propulse.ports.errors import (
    CostCapExceeded,
    EnsembleBusy,
    LlmUnavailable,
    OfferNotFound,
    StoreError,
)
from tests.fixtures.adapt_rig import Rig
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.jobs import MemoryJobs

WINNER_MARKER = "PROPULSE-RECRUITER-WINNER"
CONFIG = "c" * 16
RUN_KEY = "a" * 16
PROMPTS = {adapter: f"{index}" * 16 for index, adapter in enumerate(EnsembleAdapter)}


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def winner_document() -> CvDocument:
    """The recruiter's candidate: the adapted CV with a summary of its own."""
    return adapted_document().model_copy(
        update={"summary": (f"{WINNER_MARKER} Architect of retrieval platforms.",)}
    )


def kept(adapter: EnsembleAdapter, *, judged: bool = True) -> CandidateRecord:
    scores = (
        {
            "keyword_recall": 80,
            "narrative_coherence": 75,
            "tone_alignment": 70,
            "verdict": f"The {adapter.value} candidate reads clearly.",
        }
        if judged
        else {}
    )
    return CandidateRecord(
        adapter=adapter,
        outcome=CandidateOutcome.KEPT,
        cv=winner_document() if adapter is EnsembleAdapter.RECRUITER else adapted_document(),
        section_header_regularity=86,
        factual_preservation="enforced",
        missing_keywords=("Kubernetes",),
        **scores,
    )


def dropped(adapter: EnsembleAdapter) -> CandidateRecord:
    return CandidateRecord(adapter=adapter, outcome=CandidateOutcome.DROPPED, drop_reason="timeout")


def record(offer: Offer, status: RunStatus) -> EnsembleRecord:
    """A stored run of ``status``: recruiter wins ``ok`` and ``degraded``."""
    ats, recruiter, balanced = EnsembleAdapter
    common = {
        "id": uuid7(),
        "created_at": "2026-10-03T08:00:00.000Z",
        "offer_id": offer.id,
        "run_key": RUN_KEY,
        "config_version": CONFIG,
        "status": status,
    }
    if status is RunStatus.OK:
        rows: tuple[CandidateRecord, ...] = (kept(ats), kept(recruiter), kept(balanced))
        return EnsembleRecord(
            **common, winner=recruiter, rationale="It tells one story.", candidates=rows
        )
    if status is RunStatus.DEGRADED:
        rows = (dropped(ats), kept(recruiter), dropped(balanced))
        return EnsembleRecord(
            **common,
            reason="ats dropped: timeout; balanced dropped: timeout",
            winner=recruiter,
            rationale="The only survivor.",
            candidates=rows,
        )
    if status is RunStatus.NO_SURVIVOR:
        rows = tuple(dropped(adapter) for adapter in EnsembleAdapter)
        return EnsembleRecord(
            **common,
            reason="ats dropped: timeout; recruiter dropped: timeout; balanced dropped: timeout",
            candidates=rows,
        )
    rows = (kept(ats, judged=False), kept(recruiter, judged=False), kept(balanced, judged=False))
    return EnsembleRecord(
        **common,
        reason="judge unavailable: timeout",
        judge_failure="timeout",
        candidates=rows,
    )


class Scripted:
    """The Ensemble's ``record(offer)``: answers ``answer`` or raises it; counts its calls."""

    def __init__(self, answer: Callable[[Offer], EnsembleRecord] | Exception) -> None:
        self.answer = answer
        self.calls: list[UUID] = []
        self.rekey: Callable[[Offer], str] | None = None
        """Gives each answered run the key the Offer's current inputs give, when set."""

    def __call__(self, offer: Offer) -> EnsembleRecord:
        self.calls.append(offer.id)
        if isinstance(self.answer, Exception):
            raise self.answer
        answered = self.answer(offer)
        if self.rekey is None:
            return answered
        return answered.model_copy(update={"run_key": self.rekey(offer)})


class MemoryFallbacks:
    """An in-memory ``EnsembleFallbackRepository``; fails its writes when told to."""

    def __init__(self) -> None:
        self.rows: list[EnsembleFallback] = []
        self.fail = False

    def add(self, fallback: NewEnsembleFallback) -> EnsembleFallback:
        if self.fail:
            raise StoreError("the store failed to record the Ensemble fallback")
        stored = EnsembleFallback(
            **fallback.model_dump(), id=uuid7(), created_at="2026-10-03T08:00:00.000Z"
        )
        self.rows = [*self.rows, stored]
        return stored

    def latest_for(self, adaptation_run_key: str) -> EnsembleFallback | None:
        found = [row for row in self.rows if row.adaptation_run_key == adaptation_run_key]
        return found[-1] if found else None


class Harness:
    """The rig's baseline stage wrapped by :class:`EnsembleAdapt` over a scripted Ensemble."""

    def __init__(
        self,
        answer: Callable[[Offer], EnsembleRecord] | Exception,
        *,
        prompts: dict[EnsembleAdapter, str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.rig = Rig(adapted_document(), reuse_adopted=True)
        self.ensemble = Scripted(answer)
        self.ensemble.rekey = self.run_key_now
        self.fallbacks = MemoryFallbacks()
        self.lines: list[str] = []
        known = dict(PROMPTS) if prompts is None else prompts
        self.stage = EnsembleAdapt(
            self.rig.stage.run,
            self.ensemble,
            adaptations=self.rig.adaptations,
            fallbacks=self.fallbacks,
            ledger=self.rig.ledger,
            input_hash=self.digest,
            adapt_config=self.rig.stage.config_version,
            prompt_versions=lambda: dict(known),
            **({} if clock is None else {"clock": clock}),
        )

    def digest(self, offer: Offer) -> str:
        return self.rig.stage.inputs_of(offer).input_hash()

    def run_key_now(self, offer: Offer) -> str:
        """The whole Ensemble run's key for the Offer's current inputs."""
        return ensemble_run_key_of(offer.id, self.digest(offer), CONFIG)

    @property
    def offer(self) -> Offer:
        return self.rig.offer

    def run(self, *, force: bool = False) -> StageResult[Adaptation]:
        return self.stage.run(self.offer, force=force, on_progress=self.lines.append)

    def current(self) -> Adaptation | None:
        """What every reader of the current adaptation reads."""
        return self.rig.adaptations.latest_cached(self.rig.stage.cache_key(self.offer))


def _status(status: RunStatus) -> Callable[[Offer], EnsembleRecord]:
    return lambda offer: record(offer, status)


# ------------------------------------------------------------------------ a winner


@pytest.mark.parametrize("status", [RunStatus.OK, RunStatus.DEGRADED])
def test_the_winner_becomes_the_offers_adapted_cv(status: RunStatus, sink: RecordingSink) -> None:
    rig = Harness(_status(status))

    result = rig.run()

    current = rig.current()
    assert current is not None and result.artifact == current
    assert result.status == "ok" and not result.cache_hit
    assert current.source == "ensemble" and current.adopted
    assert current.ensemble_winner == "recruiter"
    assert current.cv_document == winner_document()
    assert current.missing_keywords == ("Kubernetes",)
    assert current.tone_violations == ()
    assert current.prompt_version == PROMPTS[EnsembleAdapter.RECRUITER]
    [stored] = [row for row in rig.rig.adaptations.rows if row.source == "ensemble"]
    assert stored.ensemble_run_id is not None
    assert stored.run_key == adopted_run_key(rig.run_key_now(rig.offer), stored.ensemble_run_id)
    baseline = rig.rig.adaptations.rows[0]
    assert baseline.source == "baseline" and stored.cache_key == baseline.cache_key
    assert rig.lines[-2:] == [WRITING_LINE, f"Ensemble: winner recruiter ({status.value})"]
    assert rig.fallbacks.rows == []
    [entry] = sink.by_event(ADOPTED_EVENT)
    assert entry.component.value == "ensemble" and entry.status == status.value
    assert entry.payload == {"run_id": str(stored.ensemble_run_id), "winner": "recruiter"}
    assert entry.run_key == stored.run_key
    assert WINNER_MARKER not in sink.dumps() and ADAPTED_MARKER not in sink.dumps()
    assert sink.by_event(FALLBACK_EVENT) == []


def test_the_winner_is_linked_to_its_own_call_in_the_ledger() -> None:
    rig = Harness(_status(RunStatus.OK))

    rig.run()

    adopted = rig.current()
    assert adopted is not None
    digest = rig.digest(rig.offer)
    own = ensemble_run_key(EnsembleAdapter.RECRUITER, rig.offer.id, digest, CONFIG)
    assert rig.rig.ledger.cache_hits[-1] == ("ENSEMBLE_RECRUITER", adopted.run_key, own)


def test_a_rerun_without_force_is_a_cache_hit_on_the_winner_and_runs_no_ensemble() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.run()
    adopted = rig.current()
    calls = len(rig.rig.adapter_calls())

    again = rig.run()

    assert again.cache_hit and again.status == "ok"
    assert again.artifact == adopted  # flagged by a keyword, still the cache hit
    assert len(rig.ensemble.calls) == 1
    assert len(rig.rig.adapter_calls()) == calls


def test_a_forced_run_reruns_the_baseline_then_the_ensemble() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.run()
    calls = len(rig.rig.adapter_calls())

    forced = rig.run(force=True)

    assert len(rig.ensemble.calls) == 2
    assert len(rig.rig.adapter_calls()) > calls
    current = rig.current()
    assert current is not None and current.adopted and forced.artifact == current
    adopted = [row for row in rig.rig.adaptations.rows if row.adopted]
    assert len({row.run_key for row in adopted}) == 2  # one adoption per stored run


# ------------------------------------------------------------------------ the baseline kept


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (
            RunStatus.NO_SURVIVOR,
            "no candidate survived: ats dropped: timeout; recruiter dropped: timeout; "
            "balanced dropped: timeout",
        ),
        (RunStatus.JUDGE_UNAVAILABLE, "the Judge was unavailable: timeout"),
    ],
)
def test_without_a_winner_the_baseline_stays_with_its_reason(
    status: RunStatus, reason: str, sink: RecordingSink
) -> None:
    rig = Harness(_status(status))

    result = rig.run()

    current = rig.current()
    assert current is not None and current.source == "baseline"
    assert result.status == "ok" and result.artifact == current
    assert result.run_key == current.run_key
    [fallback] = rig.fallbacks.rows
    assert fallback.adaptation_run_key == current.run_key
    assert fallback.reason == reason and fallback.ensemble_run_id is not None
    assert rig.lines[-2:] == [WRITING_LINE, f"Ensemble: kept the baseline: {reason}"]
    [entry] = sink.by_event(FALLBACK_EVENT)
    assert entry.component.value == "ensemble" and entry.status == "baseline_kept"
    assert entry.payload == {"reason": reason, "run_id": str(fallback.ensemble_run_id)}
    assert sink.by_event(ADOPTED_EVENT) == []


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (CostCapExceeded(month_to_date=10, projection=5, cap=12), COST_CAP_REASON),
        (EnsembleBusy(1), BUSY_REASON),
        (StoreError("PROPULSE-SECRET the run could not be stored"), STORE_REASON),
        (LlmUnavailable("PROPULSE-SECRET down"), UNAVAILABLE_REASON),
        (RuntimeError("PROPULSE-SECRET"), "the Ensemble failed: RuntimeError"),
    ],
)
def test_an_ensemble_that_raises_keeps_the_baseline_and_never_fails_the_job(
    error: Exception, reason: str, sink: RecordingSink
) -> None:
    rig = Harness(error)

    result = rig.run()

    current = rig.current()
    assert current is not None and current.source == "baseline"
    assert result.status == "ok" and result.artifact == current
    [fallback] = rig.fallbacks.rows
    assert fallback.reason == reason and fallback.ensemble_run_id is None
    assert rig.lines[-1] == f"Ensemble: kept the baseline: {reason}"
    assert "PROPULSE-SECRET" not in sink.dumps()
    assert sink.by_event(FALLBACK_EVENT)[0].payload["run_id"] is None


def test_a_winner_that_cannot_be_stored_keeps_the_baseline(sink: RecordingSink) -> None:
    rig = Harness(_status(RunStatus.OK))
    original = rig.rig.adaptations.add

    def add_once(adaptation: NewAdaptation) -> Adaptation:
        if adaptation.source == "ensemble":
            raise StoreError("the store failed to write the adaptation")
        return original(adaptation)

    rig.rig.adaptations.add = add_once  # type: ignore[method-assign]

    result = rig.run()

    current = rig.current()
    assert current is not None and current.source == "baseline" and result.artifact == current
    assert [row.reason for row in rig.fallbacks.rows] == [NOT_STORED_REASON]
    assert rig.fallbacks.rows[0].ensemble_run_id is not None
    assert sink.by_event(ADOPTED_EVENT) == []


def test_a_fallback_that_cannot_be_recorded_still_keeps_the_baseline(
    sink: RecordingSink,
) -> None:
    rig = Harness(_status(RunStatus.NO_SURVIVOR))
    rig.fallbacks.fail = True

    result = rig.run()

    assert result.status == "ok" and result.artifact == rig.current()
    [entry] = sink.by_event(FALLBACK_EVENT)
    assert entry.level == "error" and entry.status == "not_recorded"
    assert entry.payload["error_type"] == "StoreError"


def test_a_long_reason_is_cut_in_the_payload_and_kept_whole_in_the_detail(
    sink: RecordingSink,
) -> None:
    long = "x" * 450

    def answer(offer: Offer) -> EnsembleRecord:
        base = record(offer, RunStatus.NO_SURVIVOR)
        return base.model_copy(update={"reason": long})

    rig = Harness(answer)

    rig.run()

    [entry] = sink.by_event(FALLBACK_EVENT)
    assert entry.payload["reason"] == f"no candidate survived: {long}"[:200]
    assert entry.detail == {"reason": f"no candidate survived: {long}"}
    assert rig.fallbacks.rows[0].reason == f"no candidate survived: {long}"


# ------------------------------------------------------------------------ no Ensemble run


def test_a_baseline_that_does_not_end_ok_ends_the_job_as_before() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.rig.gateway.replies = {
        **rig.rig.gateway.replies,
        LlmRole.CV_ADAPTER: [LlmUnavailable("the model is down")],
    }

    result = rig.run()

    assert result.status == "failed"
    assert rig.ensemble.calls == []
    assert rig.fallbacks.rows == []
    assert WRITING_LINE not in rig.lines


def test_a_cache_hit_on_the_baseline_runs_no_ensemble() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.rig.stage.run(rig.offer)  # the baseline, stored before the Ensemble was on

    result = rig.run()

    assert result.cache_hit and result.artifact is not None
    assert result.artifact.source == "baseline"
    assert rig.ensemble.calls == []


# ------------------------------------------------------------------------ the reasons


def test_an_unknown_error_is_named_by_its_type_only() -> None:
    assert raised_reason(RuntimeError("PROPULSE-SECRET")) == "the Ensemble failed: RuntimeError"


# ------------------------------------------------------------------------ through the job


def _job(rig: Harness, jobs: MemoryJobs) -> None:
    def find(ref: UUID | int) -> Offer:
        if ref in (rig.offer.id, rig.offer.display_no):
            return rig.offer
        raise OfferNotFound(str(ref))

    stages: dict[StageName, StageRun] = {
        "adapt": adapt_stage(rig.stage.run),
        "answers": answers_stage(rig.rig.answers.run),
    }
    runner = JobRunner(jobs, find, stages)
    job, _ = jobs.start(rig.offer.id, rig.offer.display_no, force=False)
    runner.run(job)


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        (_status(RunStatus.OK), "Ensemble: winner recruiter (ok)"),
        (CostCapExceeded(month_to_date=10, projection=5, cap=12), "Ensemble: kept the baseline:"),
    ],
)
def test_the_job_keeps_its_stage_list_and_ends_ok_either_way(
    answer: Callable[[Offer], EnsembleRecord] | Exception, line: str
) -> None:
    rig = Harness(answer)
    jobs = MemoryJobs()

    _job(rig, jobs)

    [job] = jobs.jobs.values()
    assert job.status is JobStatus.FINISHED and job.result == "ok"
    events = jobs.events_after(job.id, 0)
    assert [event.stage for event in events if event.status == "ok"] == ["adapt", "answers"]
    annotations = [event.annotation for event in events]
    assert WRITING_LINE in annotations
    assert any(annotation.startswith(line) for annotation in annotations)
    assert annotations.index(WRITING_LINE) < annotations.index("CV adapted for Offer #1")


# ------------------------------------------------------------------------ the review's cases


def _tone_dirty() -> CvDocument:
    """The adapted CV with a banned phrase: the baseline only flags it."""
    return adapted_document().model_copy(
        update={"summary": (f"{ADAPTED_MARKER} Passionate architect of retrieval platforms.",)}
    )


def test_with_the_ensemble_off_a_winner_is_no_cache_hit_and_the_baseline_comes_back() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.run()
    assert rig.current() is not None and rig.current().adopted  # type: ignore[union-attr]
    rig.rig.reuse_adopted = False
    off = rig.rig.build()

    result = off.run(rig.offer)

    assert not result.cache_hit and result.status == "ok"
    current = rig.current()
    assert current is not None and current.source == "baseline"


def test_a_forced_run_kept_clean_over_a_winner_still_runs_the_ensemble() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.run()
    first = rig.current()
    rig.rig.gateway.replies = {**rig.rig.gateway.replies, LlmRole.CV_ADAPTER: [_tone_dirty()]}

    result = rig.run(force=True)

    assert len(rig.ensemble.calls) == 2  # the flagged rerun was kept-clean, the Ensemble ran
    current = rig.current()
    assert current is not None and current.adopted and current != first
    assert result.status == "ok" and result.artifact == current


def test_a_forced_run_kept_clean_whose_ensemble_fails_records_against_the_current_one() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.run()
    winner = rig.current()
    assert winner is not None
    rig.rig.gateway.replies = {**rig.rig.gateway.replies, LlmRole.CV_ADAPTER: [_tone_dirty()]}
    rig.ensemble.answer = CostCapExceeded(month_to_date=10, projection=5, cap=12)

    result = rig.run(force=True)

    assert result.status == "failed" and result.kept_current  # the job ends as before
    assert rig.current() == winner
    [fallback] = rig.fallbacks.rows
    assert fallback.adaptation_run_key == winner.run_key
    assert fallback.reason == COST_CAP_REASON and fallback.reason.endswith(RETRY_HINT)


def test_a_forced_run_whose_ensemble_fails_records_against_the_new_baseline() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.run()
    rig.ensemble.answer = EnsembleBusy(1)

    result = rig.run(force=True)

    current = rig.current()
    assert current is not None and current.source == "baseline"
    assert result.status == "ok" and result.artifact == current
    [fallback] = rig.fallbacks.rows
    assert (fallback.adaptation_run_key, fallback.reason) == (current.run_key, BUSY_REASON)


def test_a_run_on_other_inputs_is_never_adopted() -> None:
    rig = Harness(_status(RunStatus.OK))
    rig.ensemble.rekey = None  # the stored run's key is not the one these inputs give

    result = rig.run()

    current = rig.current()
    assert current is not None and current.source == "baseline" and result.artifact == current
    assert [row.reason for row in rig.fallbacks.rows] == [INPUTS_CHANGED_REASON]


def test_a_winner_without_a_known_prompt_version_is_not_adopted() -> None:
    rig = Harness(_status(RunStatus.OK), prompts={})

    rig.run()

    current = rig.current()
    assert current is not None and current.source == "baseline"
    assert [row.reason for row in rig.fallbacks.rows] == [NO_PROMPT_REASON]


def test_a_ledger_row_that_cannot_be_written_only_unmarks_the_winner(sink: RecordingSink) -> None:
    rig = Harness(_status(RunStatus.OK))

    def refuse(role: str, run_key: str, original_run_key: str) -> None:
        raise StoreError("the ledger is locked")

    rig.rig.ledger.record_cache_hit = refuse  # type: ignore[method-assign]

    result = rig.run()

    current = rig.current()
    assert current is not None and current.adopted and result.artifact == current
    [entry] = sink.by_event(UNLINKED_EVENT)
    assert entry.level == "warning" and entry.payload == {"error_type": "StoreError"}
    assert len(sink.by_event(ADOPTED_EVENT)) == 1


def test_a_fallback_result_lasts_the_whole_step() -> None:
    ticks = iter(range(100))
    rig = Harness(
        CostCapExceeded(month_to_date=10, projection=5, cap=12), clock=lambda: float(next(ticks))
    )

    result = rig.run()

    assert result.status == "ok" and result.duration_ms == 1000
