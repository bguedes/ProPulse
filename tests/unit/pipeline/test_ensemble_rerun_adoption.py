"""Story 4.6: a re-run's winner adopted through the 4.3b path, the baseline never recomputed.

The harness is 4.3b's: the real ``AdaptStage`` on in-memory stores behind :class:`EnsembleAdapt`.
A generation adapts the Offer first; then :meth:`EnsembleAdapt.adopt` receives a re-run's stored
run, as the service hands it over, and the baseline adaptation stage is never called again.
"""

from collections.abc import Iterator

import pytest

from propulse import observability
from propulse.domain.ensemble import EnsembleAdapter, RunStatus
from propulse.domain.ensemble_adoption import adopted_run_key
from propulse.pipeline.ensemble_adoption import ADOPTED_EVENT, FALLBACK_EVENT
from propulse.ports.errors import StoreError
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.pipeline.test_ensemble_adoption import Harness, record, winner_document


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _rerun(rig: Harness, status: RunStatus):  # noqa: ANN202 - a stored run
    """A re-run's stored run on the Offer's current inputs, with an id of its own."""
    return record(rig.offer, status).model_copy(update={"run_key": rig.run_key_now(rig.offer)})


def test_a_reruns_winner_is_adopted_without_recomputing_the_baseline(sink: RecordingSink) -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.NO_SURVIVOR))
    rig.run()  # generation: the baseline kept, the Ensemble gave no winner
    baseline = rig.current()
    assert baseline is not None and not baseline.adopted
    adapter_calls = len(rig.rig.adapter_calls())
    rerun = _rerun(rig, RunStatus.OK)

    adopted = rig.stage.adopt(rig.offer, rerun)

    assert len(rig.rig.adapter_calls()) == adapter_calls  # AdaptStage was not called
    current = rig.current()
    assert adopted is not None and current == adopted
    assert current.source == "ensemble" and current.ensemble_run_id == rerun.id
    assert current.ensemble_winner == "recruiter"
    assert current.cv_document == winner_document()
    assert current.cache_key == baseline.cache_key
    assert current.run_key == adopted_run_key(rerun.run_key, rerun.id)
    baselines = [row for row in rig.rig.adaptations.rows if row.source == "baseline"]
    assert len(baselines) == 1  # no new baseline adaptation
    [entry] = sink.by_event(ADOPTED_EVENT)
    assert entry.payload == {"run_id": str(rerun.id), "winner": "recruiter"}


def test_a_second_rerun_replaces_an_earlier_winner() -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.OK))
    rig.run()
    first = rig.current()
    assert first is not None and first.adopted

    adopted = rig.stage.adopt(rig.offer, _rerun(rig, RunStatus.DEGRADED))

    assert adopted is not None and rig.current() == adopted
    assert adopted.run_key != first.run_key
    assert adopted.ensemble_run_id != first.ensemble_run_id


def test_a_rerun_without_a_winner_keeps_the_current_cv_and_records_why(
    sink: RecordingSink,
) -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.OK))
    rig.run()
    before = rig.current()
    assert before is not None
    rerun = _rerun(rig, RunStatus.NO_SURVIVOR)

    assert rig.stage.adopt(rig.offer, rerun) is None

    assert rig.current() == before
    [fallback] = rig.fallbacks.rows
    assert fallback.adaptation_run_key == before.run_key
    assert fallback.ensemble_run_id == rerun.id
    assert fallback.reason.startswith("no candidate survived")
    assert sink.by_event(FALLBACK_EVENT)[-1].status == "baseline_kept"


def test_a_rerun_without_a_current_adaptation_adopts_nothing_and_says_so(
    sink: RecordingSink,
) -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.OK))
    rerun = _rerun(rig, RunStatus.OK)

    assert rig.stage.adopt(rig.offer, rerun) is None

    assert rig.current() is None
    assert rig.fallbacks.rows == []
    assert rig.rig.adapter_calls() == []
    [entry] = sink.by_event(FALLBACK_EVENT)
    assert entry.status == "no_current_adaptation"
    assert entry.payload == {"run_id": str(rerun.id)}


def test_a_rerun_on_other_inputs_is_never_adopted() -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.OK))
    rig.run()
    before = rig.current()

    stale = record(rig.offer, RunStatus.OK)  # its key is not the current inputs'

    assert rig.stage.adopt(rig.offer, stale) is None
    assert rig.current() == before
    assert rig.fallbacks.rows[-1].reason == "the inputs changed during the run"


def test_a_store_that_cannot_be_read_never_raises(sink: RecordingSink) -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.OK))
    rig.run()
    rerun = _rerun(rig, RunStatus.OK)

    def broken(cache_key: str) -> None:
        raise StoreError("the store failed")

    rig.rig.adaptations.latest_cached = broken  # type: ignore[method-assign]

    assert rig.stage.adopt(rig.offer, rerun) is None
    entry = sink.by_event(FALLBACK_EVENT)[-1]
    assert entry.status == "not_recorded"
    assert entry.payload is not None and entry.payload["run_id"] == str(rerun.id)


def test_the_winner_stays_the_judges_adapter() -> None:
    rig = Harness(lambda offer: record(offer, RunStatus.NO_SURVIVOR))
    rig.run()

    adopted = rig.stage.adopt(rig.offer, _rerun(rig, RunStatus.OK))

    assert adopted is not None
    assert adopted.ensemble_winner == EnsembleAdapter.RECRUITER.value
    assert not adopted.ensemble_overridden
