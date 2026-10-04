"""Story 4.5: the user overrules the Judge, through every row of the matrix, on in-memory stores.

The service reads the latest stored run, refuses a stale run, an unkept candidate, changed
inputs or a submitted Application (again under the write lock), and appends the override with
the adaptation adopting it; what is checked is what every reader of
the current adaptation sees (``latest_cached`` under AdaptStage's cache key), the override
recorded, the ledger link, the audit entry and that no CV text reaches it.
"""

from collections.abc import Callable, Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.store.ensemble_overrides import matches
from propulse.domain.adaptation import Adaptation, AdaptInputs, NewAdaptation, run_key
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    DiscardGate,
    EnsembleAdapter,
    GateFailure,
    RunStatus,
    ensemble_run_key,
    ensemble_run_key_of,
)
from propulse.domain.ensemble_override import EnsembleOverride, NewEnsembleOverride
from propulse.domain.ensemble_record import CandidateOutcome, CandidateRecord, EnsembleRecord
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.pipeline.ensemble_adoption import UNLINKED_EVENT
from propulse.pipeline.ensemble_override import OVERRIDDEN_EVENT, EnsembleOverrides
from propulse.pipeline.stages.adapt_records import reusable
from propulse.ports.errors import (
    ApplicationSubmitted,
    NotSelectable,
    OfferNotHydrated,
    OverrideInputsChanged,
    OverrideStale,
    StoreError,
)
from tests.fixtures.adaptation import ADAPTED_MARKER, MemoryAdaptations, adapted_document
from tests.fixtures.answers import MemoryApplications, application_of
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.ensemble import inputs_for
from tests.fixtures.scoring import MemoryLedger, offer

RECRUITER_MARKER = "PROPULSE-RECRUITER-CHOSEN"
CONFIG = "c" * 16
ADAPT_CONFIG = "d" * 16
PROMPTS = {adapter: f"{index}" * 16 for index, adapter in enumerate(EnsembleAdapter)}
ATS, RECRUITER, BALANCED = EnsembleAdapter


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def recruiter_document() -> CvDocument:
    return adapted_document().model_copy(
        update={"summary": (f"{RECRUITER_MARKER} Architect of retrieval platforms.",)}
    )


def kept(adapter: EnsembleAdapter) -> CandidateRecord:
    return CandidateRecord(
        adapter=adapter,
        outcome=CandidateOutcome.KEPT,
        cv=recruiter_document() if adapter is RECRUITER else adapted_document(),
        section_header_regularity=86,
        factual_preservation="enforced",
        missing_keywords=("Kubernetes",) if adapter is RECRUITER else (),
    )


def discarded(adapter: EnsembleAdapter) -> CandidateRecord:
    return CandidateRecord(
        adapter=adapter,
        outcome=CandidateOutcome.DISCARDED,
        failures=(GateFailure(gate=DiscardGate.TONE, codes=("em_dash",)),),
    )


def dropped(adapter: EnsembleAdapter) -> CandidateRecord:
    return CandidateRecord(adapter=adapter, outcome=CandidateOutcome.DROPPED, drop_reason="timeout")


def stored_run(
    target: Offer, *, winner: EnsembleAdapter | None = ATS, rows: tuple[CandidateRecord, ...] = ()
) -> EnsembleRecord:
    """A stored run on ``target``'s current inputs: ``ats`` wins, all three kept, by default."""
    digest = inputs_for(target).input_hash()
    candidates = rows or (kept(ATS), kept(RECRUITER), kept(BALANCED))
    survivors = sum(row.outcome is CandidateOutcome.KEPT for row in candidates)
    common = {
        "id": uuid7(),
        "created_at": "2026-10-03T08:00:00.000Z",
        "offer_id": target.id,
        "run_key": ensemble_run_key_of(target.id, digest, CONFIG),
        "config_version": CONFIG,
        "candidates": candidates,
    }
    if winner is None:
        return EnsembleRecord(
            **common,
            status=RunStatus.JUDGE_UNAVAILABLE,
            reason="judge unavailable: timeout",
            judge_failure="timeout",
        )
    status = RunStatus.OK if survivors >= 2 else RunStatus.DEGRADED
    return EnsembleRecord(
        **common,
        status=status,
        reason=None if status is RunStatus.OK else "balanced discarded by tone",
        winner=winner,
        rationale="It tells one story.",
    )


class MemoryOverrides:
    """An in-memory ``EnsembleOverrideRepository`` writing adoptions into ``adaptations``.

    Like the store, it checks the adoption against the override, then runs ``verify`` before
    writing anything.
    """

    def __init__(self, adaptations: MemoryAdaptations) -> None:
        self.adaptations = adaptations
        self.rows: list[EnsembleOverride] = []
        self.fail = False

    def add(
        self,
        override: NewEnsembleOverride,
        adoption: NewAdaptation,
        *,
        verify: Callable[[], None],
    ) -> tuple[EnsembleOverride, Adaptation]:
        if self.fail or not matches(override, adoption):
            raise StoreError("the store failed to record the Ensemble override")
        verify()
        adopted = self.adaptations.add(adoption)  # raises before the override is kept
        stored = EnsembleOverride(
            **override.model_dump(), id=uuid7(), chosen_at="2026-10-03T08:01:00.000Z"
        )
        self.rows = [*self.rows, stored]
        return stored, adopted

    def latest_for_run(self, run_id: UUID) -> EnsembleOverride | None:
        found = [row for row in self.rows if row.ensemble_run_id == run_id]
        return found[-1] if found else None


class FailingLedger(MemoryLedger):
    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        raise StoreError("the ledger failed")


class Harness:
    """The service over in-memory stores, one Offer, its current inputs and its latest run.

    ``runs`` and ``input_steps`` script what successive reads answer: each read takes the next
    one and the last repeats, so a test can change the store between the first read and the
    check made under the write lock.
    """

    def __init__(self) -> None:
        self.offer = offer(3)
        self.inputs: AdaptInputs = inputs_for(self.offer)
        self.run = stored_run(self.offer)
        self.runs: list[EnsembleRecord] = []
        self.input_steps: list[AdaptInputs] = []
        self.adaptations = MemoryAdaptations()
        self.overrides = MemoryOverrides(self.adaptations)
        self.applications = MemoryApplications({self.offer.id: application_of(self.offer)})
        self.ledger: MemoryLedger = MemoryLedger()
        self.adapt_config = ADAPT_CONFIG
        self.inputs_error: Exception | None = None

    def _latest(self, offer_id: UUID) -> EnsembleRecord | None:
        if offer_id != self.offer.id:
            return None
        if self.runs:
            self.run = self.runs.pop(0)
        return self.run

    def _inputs_of(self, target: Offer) -> AdaptInputs:
        if self.inputs_error is not None:
            raise self.inputs_error
        if self.input_steps:
            self.inputs = self.input_steps.pop(0)
        return self.inputs

    def service(self) -> EnsembleOverrides:
        return EnsembleOverrides(
            self._find,
            self._latest,
            self.overrides,
            self.applications,
            self.adaptations,
            self.ledger,
            inputs_of=self._inputs_of,
            adapt_config=self.adapt_config,
            prompt_versions=lambda: PROMPTS,
        )

    def _find(self, ref: UUID | int) -> Offer:
        assert ref in (self.offer.id, self.offer.display_no)
        return self.offer

    def mark(self, status: ApplicationStatus) -> None:
        current = application_of(self.offer)
        self.applications.applications = {
            self.offer.id: current.model_copy(update={"status": status})
        }

    @property
    def cache_key(self) -> str:
        return run_key(self.offer.id, self.inputs.input_hash(), self.adapt_config)

    def current(self) -> Adaptation | None:
        """What every reader of the current adaptation reads: the latest under the cache key."""
        return self.adaptations.latest_cached(self.cache_key)

    def live(self) -> EnsembleAdapter | None:
        return self.service().live(self.offer, self.run)

    def nothing_stored(self) -> bool:
        return self.overrides.rows == [] and self.adaptations.rows == []


# ------------------------------------------------------------------------------ the matrix


def test_overrule_stores_the_choice_adopts_the_recruiter_and_audits_it(
    sink: RecordingSink,
) -> None:
    rig = Harness()

    offer_seen, run_seen, stored = rig.service().choose(3, rig.run.id, RECRUITER)

    assert offer_seen == rig.offer and run_seen == rig.run  # the Judge's decision unchanged
    assert run_seen.winner is ATS
    assert (stored.from_adapter, stored.to_adapter) == (ATS, RECRUITER)
    assert stored.overrules and not stored.unjudged
    assert stored.application_id == application_of(rig.offer).id
    assert stored.ensemble_run_id == rig.run.id and stored.offer_id == rig.offer.id
    current = rig.current()
    assert current is not None and current.run_key == stored.adaptation_run_key
    assert current.cv_document == recruiter_document()  # the package's CV is the recruiter's
    assert current.source == "ensemble" and current.ensemble_winner == "recruiter"
    assert current.ensemble_overridden is True and current.ensemble_unjudged is False
    assert current.ensemble_run_id == rig.run.id
    assert current.missing_keywords == ("Kubernetes",) and current.tone_violations == ()
    assert current.prompt_version == PROMPTS[RECRUITER]
    assert current.target_language == rig.inputs.target_language
    assert current.cv_version == rig.inputs.cv_version
    own = ensemble_run_key(RECRUITER, rig.offer.id, rig.inputs.input_hash(), CONFIG)
    assert rig.ledger.cache_hits == [("ENSEMBLE_RECRUITER", current.run_key, own)]
    [entry] = sink.by_event(OVERRIDDEN_EVENT)
    assert entry.component == "judge" and entry.actor == "bruno"
    assert entry.offer_id == rig.offer.id and entry.status == "overridden"
    assert entry.payload == {"run_id": str(rig.run.id), "from": "ats", "to": "recruiter"}
    assert RECRUITER_MARKER not in sink.dumps() and ADAPTED_MARKER not in sink.dumps()
    assert rig.live() is RECRUITER


def test_back_to_the_judge_records_an_override_back_and_adopts_its_pick(
    sink: RecordingSink,
) -> None:
    rig = Harness()
    service = rig.service()
    service.choose(3, rig.run.id, RECRUITER)

    _, _, back = service.choose(3, rig.run.id, ATS)

    assert (back.from_adapter, back.to_adapter) == (ATS, ATS) and not back.overrules
    current = rig.current()
    assert current is not None and current.ensemble_winner == "ats"
    assert current.cv_document == adapted_document()
    assert not current.ensemble_overridden and not current.ensemble_unjudged  # the Judge's
    assert len(rig.overrides.rows) == 2 and len(rig.adaptations.rows) == 2
    assert len({row.run_key for row in rig.adaptations.rows}) == 2  # each adopted once
    assert rig.live() is ATS
    statuses = [entry.status for entry in sink.by_event(OVERRIDDEN_EVENT)]
    assert statuses == ["overridden", "judge_restored"]
    assert sink.by_event(OVERRIDDEN_EVENT)[1].payload["to"] == "ats"


def test_without_a_judge_winner_a_kept_candidate_can_still_be_chosen(sink: RecordingSink) -> None:
    rig = Harness()
    rig.run = stored_run(rig.offer, winner=None)

    _, run_seen, stored = rig.service().choose(3, rig.run.id, BALANCED)

    assert run_seen.winner is None
    assert (stored.from_adapter, stored.to_adapter) == (None, BALANCED)
    assert stored.unjudged and not stored.overrules  # there was no pick to overrule
    current = rig.current()
    assert current is not None and current.ensemble_winner == "balanced"
    assert current.ensemble_unjudged is True and current.ensemble_overridden is False
    [entry] = sink.by_event(OVERRIDDEN_EVENT)
    assert entry.payload["from"] is None and entry.status == "overridden"


def test_a_run_that_is_no_longer_the_latest_is_stale_and_nothing_is_stored(
    sink: RecordingSink,
) -> None:
    rig = Harness()
    shown = rig.run
    rig.run = stored_run(rig.offer)  # a newer run exists

    with pytest.raises(OverrideStale, match="no longer its latest"):
        rig.service().choose(3, shown.id, RECRUITER)

    assert rig.nothing_stored()
    assert rig.ledger.cache_hits == [] and sink.by_event(OVERRIDDEN_EVENT) == []


def test_an_offer_without_a_run_is_stale() -> None:
    rig = Harness()

    with pytest.raises(OverrideStale):
        rig.service().choose(3, uuid7(), RECRUITER)


def test_a_run_whose_inputs_changed_is_refused_with_the_rerun_remedy() -> None:
    rig = Harness()
    rig.inputs = rig.inputs.model_copy(update={"cv_version": 2})  # a new CV since the run

    with pytest.raises(OverrideInputsChanged, match="re-run the Ensemble"):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.nothing_stored()


@pytest.mark.parametrize("gone", ["discarded", "dropped"])
def test_a_candidate_the_run_did_not_keep_is_not_selectable(gone: str, sink: RecordingSink) -> None:
    rig = Harness()
    lost = discarded(BALANCED) if gone == "discarded" else dropped(BALANCED)
    rig.run = stored_run(rig.offer, rows=(kept(ATS), kept(RECRUITER), lost))

    with pytest.raises(NotSelectable, match="balanced candidate was not kept"):
        rig.service().choose(3, rig.run.id, BALANCED)

    assert rig.nothing_stored() and sink.by_event(OVERRIDDEN_EVENT) == []


@pytest.mark.parametrize(
    "status",
    [
        ApplicationStatus.SUBMITTED_MANUALLY,
        ApplicationStatus.SILENT,
        ApplicationStatus.INTERVIEW,
        ApplicationStatus.REJECTED,
        ApplicationStatus.OFFER_RECEIVED,
    ],
)
def test_an_application_marked_submitted_or_later_refuses_the_choice(
    status: ApplicationStatus,
) -> None:
    rig = Harness()
    rig.mark(status)

    with pytest.raises(ApplicationSubmitted, match="already marked submitted"):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.nothing_stored()


def test_a_frozen_package_not_yet_submitted_still_takes_a_choice() -> None:
    rig = Harness()
    rig.mark(ApplicationStatus.PACKAGE_READY)

    rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.live() is RECRUITER


# ------------------------------------------------------------------------------ the race


def test_a_newer_run_stored_between_the_read_and_the_write_refuses_the_choice() -> None:
    rig = Harness()
    shown = rig.run
    rig.runs = [shown, stored_run(rig.offer)]  # the second read, under the lock, sees a new run

    with pytest.raises(OverrideStale):
        rig.service().choose(3, shown.id, RECRUITER)

    assert rig.nothing_stored()


def test_inputs_changed_between_the_read_and_the_write_refuse_the_choice() -> None:
    rig = Harness()
    rig.input_steps = [rig.inputs, rig.inputs.model_copy(update={"cv_version": 2})]

    with pytest.raises(OverrideInputsChanged):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.nothing_stored()


def test_an_application_marked_between_the_read_and_the_write_refuses_the_choice() -> None:
    rig = Harness()
    reads = iter([ApplicationStatus.IDENTIFIED, ApplicationStatus.SUBMITTED_MANUALLY])
    original = rig.applications.for_offer

    def for_offer(offer_id: UUID) -> Application | None:
        found = original(offer_id)
        return None if found is None else found.model_copy(update={"status": next(reads)})

    rig.applications.for_offer = for_offer  # type: ignore[method-assign]

    with pytest.raises(ApplicationSubmitted):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.nothing_stored()


# ------------------------------------------------------------------------------ the live choice


def test_the_cache_invalidation_keeps_the_override_but_reports_no_live_choice() -> None:
    rig = Harness()
    rig.service().choose(3, rig.run.id, RECRUITER)
    before = rig.cache_key

    rig.adapt_config = "e" * 16  # a prompt edit: the baseline's cache key moves, the run does not

    assert rig.current() is None  # nothing adopted under the new key: the baseline re-runs
    assert len(rig.overrides.rows) == 1  # the override stays recorded
    assert rig.live() is None  # but the Brief does not show it, so neither does the run
    rig.service().choose(3, rig.run.id, BALANCED)
    current = rig.current()
    assert current is not None and current.ensemble_winner == "balanced"
    assert current.cache_key == rig.cache_key != before
    assert rig.live() is BALANCED


def test_a_regeneration_over_the_choice_reports_no_live_choice() -> None:
    rig = Harness()
    rig.service().choose(3, rig.run.id, RECRUITER)
    chosen = rig.current()
    assert chosen is not None
    fields = chosen.model_dump(exclude={"created_at"})
    rig.adaptations.add(  # a forced baseline run stored under the same key since
        NewAdaptation.model_validate(
            fields
            | {
                "run_key": "f" * 16,
                "source": "baseline",
                "ensemble_run_id": None,
                "ensemble_winner": None,
                "ensemble_overridden": False,
            }
        )
    )

    assert rig.live() is None


def test_live_is_none_before_any_choice_or_without_the_preconditions() -> None:
    rig = Harness()
    assert rig.live() is None

    rig.service().choose(3, rig.run.id, RECRUITER)
    rig.inputs_error = OfferNotHydrated(rig.offer.display_no)

    assert rig.live() is None


def test_a_chosen_adaptation_is_reused_as_a_cache_hit_even_with_the_ensemble_off() -> None:
    rig = Harness()
    rig.service().choose(3, rig.run.id, RECRUITER)
    current = rig.current()

    assert current is not None and current.flagged  # its keyword flag would call for a re-run
    assert reusable(current, reuse_adopted=False)  # but the user's choice stays (AD-23)
    unjudged = current.model_copy(update={"ensemble_overridden": False, "ensemble_unjudged": True})
    assert reusable(unjudged, reuse_adopted=False)
    judges = current.model_copy(update={"ensemble_overridden": False})
    assert not reusable(judges, reuse_adopted=False)  # a Judge's flagged winner, Ensemble off


# ------------------------------------------------------------------------------ the failures


def test_a_ledger_failure_only_unmarks_the_adoption(sink: RecordingSink) -> None:
    rig = Harness()
    rig.ledger = FailingLedger()

    rig.service().choose(3, rig.run.id, RECRUITER)

    current = rig.current()
    assert current is not None and current.ensemble_winner == "recruiter"
    assert [entry.status for entry in sink.by_event(UNLINKED_EVENT)] == ["unlinked"]
    assert len(sink.by_event(OVERRIDDEN_EVENT)) == 1


def test_a_store_failure_stores_nothing_and_audits_nothing(sink: RecordingSink) -> None:
    rig = Harness()
    rig.overrides.fail = True

    with pytest.raises(StoreError):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.adaptations.rows == [] and sink.by_event(OVERRIDDEN_EVENT) == []


def test_an_adoption_that_cannot_be_stored_keeps_no_override() -> None:
    rig = Harness()
    rig.adaptations.fail_add = True

    with pytest.raises(StoreError):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.overrides.rows == []


def test_an_offer_without_an_application_is_a_store_error() -> None:
    rig = Harness()
    rig.applications = MemoryApplications({})

    with pytest.raises(StoreError, match="no Application"):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.overrides.rows == []


def test_a_precondition_raises_before_anything_is_stored() -> None:
    rig = Harness()
    rig.inputs_error = OfferNotHydrated(rig.offer.display_no)

    with pytest.raises(OfferNotHydrated):
        rig.service().choose(3, rig.run.id, RECRUITER)

    assert rig.overrides.rows == []


def test_an_unknown_prompt_version_cannot_be_adopted() -> None:
    rig = Harness()
    service = EnsembleOverrides(
        lambda ref: rig.offer,
        lambda offer_id: rig.run,
        rig.overrides,
        rig.applications,
        rig.adaptations,
        rig.ledger,
        inputs_of=lambda target: rig.inputs,
        adapt_config=ADAPT_CONFIG,
        prompt_versions=lambda: {},
    )

    with pytest.raises(StoreError, match="could not be adopted"):
        service.choose(3, rig.run.id, RECRUITER)

    assert rig.overrides.rows == []
