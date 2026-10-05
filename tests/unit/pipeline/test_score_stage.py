"""The Scorer stage: one row per run, the cache, force, the preconditions and every failure."""

import json
from collections.abc import Iterator
from typing import get_args

import pytest
from pydantic import ValidationError

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.domain.scorable import INSUFFICIENT_TEXT, MIN_SCORABLE_CHARS
from propulse.domain.scoring import ScorerOutput
from propulse.pipeline.results import ScoreResult, ScoreStatus, StageResult, StageStatus
from propulse.pipeline.stages.score import (
    CACHE_HIT_UNRECORDED_EVENT,
    FAILED_EVENT,
    SCORED_EVENT,
    SKIPPED_EVENT,
    ScoreStage,
    load_prompt,
)
from propulse.ports.errors import (
    CostCapExceeded,
    CriteriaMissing,
    LlmSchemaViolation,
    LlmUnavailable,
    NoCvImported,
    StoreError,
)
from scripts.bench_models import OFFERS as BENCH_OFFERS
from tests.fixtures.cv.fakes import FakeGateway, MemoryInputs, RecordingSink
from tests.fixtures.scoring import (
    CRITERIA,
    MemoryCriteria,
    MemoryLedger,
    MemoryScores,
    cv_version,
    offer,
    output,
)

CHAIN = "c" * 16
BUDGET = 540.0


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """A stage on in-memory stores, with its doubles exposed."""

    def __init__(self, *replies: ScorerOutput | Exception, prompt: str | None = None) -> None:
        self.gateway = FakeGateway(*replies)
        self.criteria = MemoryCriteria(CRITERIA)
        self.inputs = MemoryInputs()
        self.inputs.versions = [cv_version()]
        self.scores = MemoryScores()
        self.ledger = MemoryLedger()
        self.stage = self.build(prompt)

    def build(self, prompt: str | None = None) -> ScoreStage:
        return ScoreStage(
            self.gateway,
            criteria=self.criteria,
            inputs=self.inputs,
            scores=self.scores,
            ledger=self.ledger,
            call_budget_s=BUDGET,
            chain_version=CHAIN,
            prompt=prompt,
        )


def test_a_score_is_persisted_and_emitted(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig(output(score=91, rationale="PROPULSE-RATIONALE: fits RAG."))
    item = offer()

    result = rig.stage.run(item)

    assert result.status == "ok" and not result.cache_hit
    stored = result.artifact
    assert stored is not None
    assert (stored.score, stored.band, stored.target_language) == (91, "high", "en")
    assert stored.run_key == stored.cache_key == result.run_key
    assert (stored.criteria_version, stored.cv_version) == (1, 1)
    assert stored.prompt_version == rig.stage.prompt_version
    assert rig.scores.rows == [stored]
    role, _, schema, budget = rig.gateway.calls[0]
    assert (role, schema, budget) == (LlmRole.SCORER, ScorerOutput, BUDGET)
    [entry] = sink.by_event(SCORED_EVENT)
    assert entry.component is Component.SCORER
    assert entry.run_key == stored.run_key
    assert entry.offer_id == item.id
    assert entry.detail is not None and "PROPULSE-RATIONALE" in entry.detail["rationale"]
    out = capsys.readouterr().out
    assert SCORED_EVENT in out
    assert "PROPULSE-RATIONALE" not in out
    assert "We build RAG platforms" not in out


def test_the_model_sees_the_offer_criteria_and_profile_but_not_the_cv_location(
    sink: RecordingSink,
) -> None:
    rig = Rig(output())

    rig.stage.run(offer())

    system, user = rig.gateway.calls[0][1]
    assert system.content == load_prompt()
    content = json.loads(user.content)
    assert set(content) == {"offer", "criteria", "profile"}
    assert content["criteria"]["working_languages"] == ["en", "fr"]
    assert set(content["profile"]) == {"skills", "latest_role"}
    assert "Berlin" not in user.content  # the CV header's location never feeds scoring
    assert content["offer"]["description"] == "We build RAG platforms."


@pytest.mark.parametrize("model_score", [100, 88, 70])
def test_the_german_bench_offer_is_capped_whatever_the_model_says(
    sink: RecordingSink, model_score: int
) -> None:
    german = next(item for item in BENCH_OFFERS if item.key == "german_required")
    rig = Rig(
        output(score=model_score, required_languages=["de"], offer_language="de", rationale="Fit.")
    )

    result = rig.stage.run(offer(title="Senior Solution Architect GenAI", description=german.text))

    assert result.artifact is not None
    assert result.artifact.score <= 69
    assert result.artifact.band == "low"
    assert "German" in result.artifact.rationale
    assert result.artifact.target_language == "en"


def test_a_french_offer_targets_french(sink: RecordingSink) -> None:
    french = next(item for item in BENCH_OFFERS if item.key == "strong_fr")
    rig = Rig(output(offer_language="fr", required_languages=["fr", "en"]))

    result = rig.stage.run(offer(description=french.text))

    assert result.artifact is not None and result.artifact.target_language == "fr"


def test_the_same_inputs_return_the_stored_result_without_a_call(sink: RecordingSink) -> None:
    rig = Rig(output(score=77))
    item = offer()
    first = rig.stage.run(item)

    again = rig.stage.run(item)

    assert again.status == "ok" and again.cache_hit
    assert again.artifact == first.artifact
    assert len(rig.gateway.calls) == 1
    assert rig.ledger.cache_hits == [("SCORER", first.run_key, first.run_key)]
    assert [entry.status for entry in sink.by_event(SCORED_EVENT)] == ["ok", "cache_hit"]


def test_a_changed_prompt_is_a_new_run_key_and_a_new_call(sink: RecordingSink) -> None:
    rig = Rig(output(score=60), output(score=61))
    item = offer()
    first = rig.stage.run(item)

    changed = rig.build(prompt=load_prompt() + "\nOne more rule.").run(item)

    assert changed.run_key != first.run_key
    assert len(rig.gateway.calls) == 2
    assert len(rig.scores.rows) == 2


def test_new_criteria_or_a_new_cv_are_new_inputs(sink: RecordingSink) -> None:
    rig = Rig(output(), output(), output())
    item = offer()
    keys = [rig.stage.run(item).run_key]
    rig.criteria.add(CRITERIA.model_copy(update={"seniority": "lead"}))
    keys.append(rig.stage.run(item).run_key)
    rig.inputs.versions = [*rig.inputs.versions, cv_version(2)]
    keys.append(rig.stage.run(item).run_key)

    assert len(set(keys)) == 3
    assert len(rig.gateway.calls) == 3


def test_force_calls_again_and_appends_a_row_the_cache_then_returns(sink: RecordingSink) -> None:
    rig = Rig(output(score=50), output(score=55))
    item = offer()
    first = rig.stage.run(item)

    forced = rig.stage.run(item, force=True)
    after = rig.stage.run(item)

    assert forced.artifact is not None and forced.artifact.score == 55
    assert forced.run_key != first.run_key
    assert forced.artifact.cache_key == first.run_key
    assert len(rig.gateway.calls) == 2
    assert len(rig.scores.rows) == 2
    assert after.cache_hit and after.artifact == forced.artifact
    assert rig.ledger.cache_hits == [("SCORER", first.run_key, forced.run_key)]


def test_force_on_unscored_inputs_uses_the_plain_run_key(sink: RecordingSink) -> None:
    rig = Rig(output())

    result = rig.stage.run(offer(), force=True)

    assert result.artifact is not None and result.artifact.run_key == result.artifact.cache_key


def test_without_criteria_nothing_is_called(sink: RecordingSink) -> None:
    rig = Rig(output())
    rig.criteria.versions = []

    with pytest.raises(CriteriaMissing, match="companion criteria set"):
        rig.stage.run(offer())

    assert rig.gateway.calls == []


def test_without_a_cv_nothing_is_called(sink: RecordingSink) -> None:
    rig = Rig(output())
    rig.inputs.versions = []

    with pytest.raises(NoCvImported, match="cv import"):
        rig.stage.run(offer())

    assert rig.gateway.calls == []


def test_the_cost_cap_degrades_and_leaves_the_offer_unscored(sink: RecordingSink) -> None:
    rig = Rig(CostCapExceeded(month_to_date=9_000_000, projection=2_000_000, cap=10_000_000))

    result = rig.stage.run(offer())

    assert result.status == "degraded"
    assert result.reason is not None and "cost cap" in result.reason
    assert result.artifact is None
    assert rig.scores.rows == []
    [entry] = sink.by_event(FAILED_EVENT)
    assert (entry.status, entry.level) == ("degraded", "warning")
    assert entry.payload == {"error_type": "CostCapExceeded"}


@pytest.mark.parametrize(
    "error", [LlmUnavailable("no server for SCORER"), LlmSchemaViolation("SCORER: bad JSON")]
)
def test_a_model_failure_fails_and_leaves_the_offer_unscored(
    sink: RecordingSink, error: Exception
) -> None:
    rig = Rig(error)

    result = rig.stage.run(offer())

    assert result.status == "failed"
    assert result.reason == str(error)
    assert rig.scores.rows == []
    assert [entry.status for entry in sink.by_event(FAILED_EVENT)] == ["failed"]


def test_a_store_failure_fails_without_leaking(sink: RecordingSink) -> None:
    rig = Rig(output())

    def broken(score: object) -> object:
        raise StoreError("INSERT INTO offer_scores VALUES ('secret')")

    rig.scores.add = broken  # type: ignore[method-assign,assignment]

    result = rig.stage.run(offer())

    assert result.status == "failed"
    assert result.reason is not None and "secret" not in result.reason


def test_an_unexpected_failure_fails_and_leaves_the_offer_unscored(sink: RecordingSink) -> None:
    rig = Rig(RuntimeError("SECRET-DETAIL"))

    result = rig.stage.run(offer())

    assert result.status == "failed"
    assert result.reason is not None and "SECRET-DETAIL" not in result.reason
    assert rig.scores.rows == []
    [entry] = sink.by_event(FAILED_EVENT)
    assert (entry.status, entry.level) == ("failed", "error")
    assert entry.payload == {"error_type": "RuntimeError"}


def test_a_ledger_failure_on_a_cache_hit_still_returns_the_stored_score(
    sink: RecordingSink,
) -> None:
    rig = Rig(output(score=77))
    item = offer()
    first = rig.stage.run(item)

    def broken(role: str, run_key: str, original_run_key: str) -> None:
        raise StoreError("ledger down")

    rig.ledger.record_cache_hit = broken  # type: ignore[method-assign]

    again = rig.stage.run(item)

    assert again.status == "ok" and again.cache_hit
    assert again.artifact == first.artifact
    assert len(rig.gateway.calls) == 1
    [unrecorded] = sink.by_event(CACHE_HIT_UNRECORDED_EVENT)
    assert unrecorded.payload == {"error_type": "StoreError"}
    assert [entry.status for entry in sink.by_event(SCORED_EVENT)] == ["ok", "cache_hit"]


THIN_SNIPPET = "Solution Architect · Example Corp · Paris"


def _thin(**changes: object) -> Offer:
    """A LinkedIn digest card: no description, the snippet is the title, company and location."""
    return offer().model_copy(
        update={
            "snippet": THIN_SNIPPET,
            "description": None,
            "hydration": "snippet_only",
            **changes,
        }
    )


@pytest.mark.parametrize("force", [False, True])
def test_a_thin_offer_is_skipped_without_a_model_call(sink: RecordingSink, force: bool) -> None:
    rig = Rig(output(score=25))
    item = _thin()

    result = rig.stage.run(item, force=force)

    assert result.status == "skipped"
    assert result.reason == INSUFFICIENT_TEXT
    assert result.artifact is None and not result.cache_hit
    assert rig.gateway.calls == []  # the fake gateway recorded no call
    assert rig.scores.rows == []
    assert rig.ledger.cache_hits == []
    assert sink.by_event(SCORED_EVENT) == [] and sink.by_event(FAILED_EVENT) == []


def test_a_thin_offer_leaves_one_skip_entry_with_its_reason_and_length_never_its_text(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig()
    item = _thin(snippet=f"{THIN_SNIPPET} · PROPULSE-SNIPPET-TEXT")

    rig.stage.run(item)

    [entry] = sink.by_event(SKIPPED_EVENT)
    assert entry.event == "offer.score_skipped"
    assert (entry.component, entry.offer_id, entry.status) == (
        Component.SCORER,
        item.id,
        "skipped",
    )
    assert entry.payload == {
        "reason": INSUFFICIENT_TEXT,
        "length": len("PROPULSE-SNIPPET-TEXT"),
        "floor": MIN_SCORABLE_CHARS,
    }
    assert entry.detail is None
    assert "PROPULSE-SNIPPET-TEXT" not in sink.dumps()
    assert "PROPULSE-SNIPPET-TEXT" not in capsys.readouterr().out


def test_a_thin_offer_is_skipped_before_the_preconditions(sink: RecordingSink) -> None:
    rig = Rig()
    rig.criteria.versions = []
    rig.inputs.versions = []

    assert rig.stage.run(_thin()).status == "skipped"


def test_a_snippet_with_enough_text_of_its_own_is_scored(sink: RecordingSink) -> None:
    rig = Rig(output(score=64))
    item = _thin(snippet=f"{THIN_SNIPPET} · {'RAG platform work. ' * 12}")

    result = rig.stage.run(item)

    assert result.status == "ok" and len(rig.gateway.calls) == 1


def test_a_hydrated_thin_offer_gets_a_real_score(sink: RecordingSink) -> None:
    rig = Rig(output(score=82))
    thin = _thin()
    assert rig.stage.run(thin).status == "skipped"

    hydrated = thin.model_copy(
        update={"description": "We build RAG platforms.", "hydration": "pasted"}
    )
    result = rig.stage.run(hydrated)

    assert result.status == "ok"
    assert result.artifact is not None and result.artifact.score == 82
    assert len(rig.gateway.calls) == 1


def test_skipped_is_the_scorer_s_own_status_and_never_a_stage_status(sink: RecordingSink) -> None:
    result = Rig().stage.run(_thin())

    assert isinstance(result, ScoreResult) and result.status == "skipped"
    assert "skipped" in get_args(ScoreStatus.__value__)
    assert "skipped" not in get_args(StageStatus.__value__)  # jobs, job events, generation
    with pytest.raises(ValidationError):
        StageResult(status="skipped")  # type: ignore[arg-type]


def test_a_hydrated_offer_scored_before_the_fix_is_scored_again_not_read_from_the_cache(
    sink: RecordingSink,
) -> None:
    rig = Rig(output(score=40), output(score=83))
    item = offer()
    first = rig.stage.run(item)
    assert first.artifact is not None
    legacy = first.artifact.model_copy(update={"text_hash": None})  # as stored before QF-2
    rig.scores.rows = [legacy]

    again = rig.stage.run(item)

    assert again.status == "ok" and not again.cache_hit
    assert again.artifact is not None and again.artifact.score == 83
    assert again.artifact.text_hash is not None
    assert len(rig.gateway.calls) == 2
