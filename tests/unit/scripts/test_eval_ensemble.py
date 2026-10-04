"""The Ensemble evaluation harness (story 4.7) on anonymised fixtures and a scripted gateway.

The real gateway (shipped routing, every local row answered by a script), the real adaptation
stage and the real Ensemble run on ten fake Offers and the synthetic persona's CV. No model is
called and nothing of the user's is read.
"""

import importlib.util
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from propulse import observability
from propulse.adapters.llm.gateway import SLOW_PATH_THRESHOLD_MS, Gateway, ProviderClient
from propulse.config.models import CallBudgets, ModelConfig, ModelRow, load_model_config
from propulse.config.pricing import load_pricing
from propulse.domain.cost import CostEntry, TokenUsage
from propulse.domain.ensemble import ADAPTER_ROLES, DroppedNode, EnsembleAdapter, EnsembleRun
from propulse.domain.evaluation import (
    MIN_CORPUS_SIZE,
    EvalResults,
    OfferOutcome,
    corpus_fingerprint,
)
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.ensemble import Ensemble
from propulse.pipeline.stages.adapt import AdaptStage
from propulse.ports.errors import CostCapExceeded, LlmUnavailable
from tests.fixtures.adaptation import (
    ADAPTED_MARKER,
    MemoryAdaptations,
    MemoryRejections,
    adapted_document,
    faithful_extractor,
)
from tests.fixtures.cv.fakes import Clock, MemoryInputs
from tests.fixtures.cv.persona import EXPERIENCE, HEADER, SUMMARY
from tests.fixtures.ensemble import (
    CHAINS,
    RATIONALE,
    decision_for,
    french_document,
    judged_adapters,
)
from tests.fixtures.scoring import MemoryLedger, MemoryScores, cv_version
from tests.unit.adapters.llm.support import InMemoryLedger, ScriptedProvider

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
OFFER_MARKER = "EVAL-FIXTURE-OFFER"
COMPANY = "Fixture Holdings"
VERDICT_TEXT = "candidate reads clearly"
JUDGE_STEP_S = SLOW_PATH_THRESHOLD_MS / 1000 + 1  # every JUDGE call "takes" 61 s
ADAPTER_STEP_S = 5.0  # every CV_ADAPTER call "takes" 5 s
EXTRACTOR = LlmRole.CLAIM_EXTRACTOR.value
JUDGE = LlmRole.JUDGE.value

type Reply = Callable[[Sequence[ChatMessage]], str]


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


harness = _load("eval_ensemble")
gate = _load("eval_gate")


@pytest.fixture(autouse=True)
def _no_sink() -> Any:  # noqa: ANN401 - a fixture's yield
    yield
    observability.configure(None)


class ScriptedModel:
    """The one local provider: answers each role from its messages, advancing a fake clock."""

    def __init__(self, clock: Clock, replies: dict[str, Reply] | None = None) -> None:
        self.clock = clock
        self.replies = replies or {}
        self.requests_sent = 0
        self.roles: list[str] = []

    @property
    def enabled(self) -> bool:
        return True

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        return 1000

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        self.requests_sent += 1
        self.roles.append(row.name)
        on_usage(TokenUsage(input_tokens=1000, output_tokens=200))
        if row.name in self.replies:
            return self.replies[row.name](messages)
        if row.name == EXTRACTOR:
            return faithful_extractor(messages).model_dump_json()
        if row.name == JUDGE:
            self.clock.now += JUDGE_STEP_S
            return decision_for(judged_adapters(messages)).model_dump_json()
        if row.name == LlmRole.CV_ADAPTER.value:
            self.clock.now += ADAPTER_STEP_S
        return adapted_document().model_dump_json()


def _rig(model: ScriptedModel, clock: Clock) -> Any:  # noqa: ANN401 - the script's Rig
    routing = load_model_config()
    providers: dict[Provider, ProviderClient] = {
        provider: model if provider is Provider.LMSTUDIO else ScriptedProvider(enabled=False)
        for provider in Provider
    }
    ledger = harness.EvalLedger(MemoryLedger())
    gateway = Gateway(routing, providers, pricing=load_pricing(), ledger=ledger, clock=clock)
    budgets = CallBudgets.of(routing)
    inputs = MemoryInputs()
    inputs.versions = [cv_version()]
    stage = AdaptStage(
        gateway,
        inputs=inputs,
        scores=MemoryScores(),
        adaptations=MemoryAdaptations(),
        rejections=MemoryRejections(),
        ledger=MemoryLedger(),
        call_budget_s=budgets.adapt,
        chain_version="d" * 16,
        extractor_budget_s=budgets.extract,
        extractor_chain_version="e" * 16,
    )
    source = harness.CorpusSource(stage)
    ensemble = Ensemble(
        source,
        gateway=gateway,
        budgets={**budgets.ensemble, LlmRole.CLAIM_EXTRACTOR: budgets.extract},
        chain_versions=CHAINS,
    )
    cv = inputs.current()
    assert cv is not None
    return harness.Rig(
        stage=stage,
        source=source,
        ensemble=ensemble,
        judge=harness.gateway_judge(gateway, budgets.ensemble[LlmRole.JUDGE]),
        cv=cv,
        required_claims=frozenset(),
        clock=clock,
    )


def _offer_text(index: int) -> dict[str, object]:
    return {
        "title": f"{OFFER_MARKER} Solution Architect {index}",
        "company": COMPANY,
        "description": (
            f"{OFFER_MARKER}-{index}: {COMPANY} builds retrieval platforms for its Paris office "
            "and hires a solution architect who designs data platforms, in English."
        ),
        "target_language": "en",
        "keywords": ["Python"],
    }


def _corpus(directory: Path, count: int = MIN_CORPUS_SIZE) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        path = directory / f"offer-{index:02d}.json"
        path.write_text(json.dumps(_offer_text(index)), encoding="utf-8")
    return directory


def _evaluate(rig: Any, corpus: Sequence[Any]) -> EvalResults:  # noqa: ANN401
    results: EvalResults = harness.evaluate(
        rig,
        corpus,
        platform="windows",
        models=harness.models_of(load_model_config()),
        config_hashes=harness.tracked_hashes(),
    )
    return results


def _sentinels() -> list[str]:
    return [
        OFFER_MARKER,
        COMPANY,
        "retrieval platforms",
        ADAPTED_MARKER,
        HEADER[0],
        HEADER[3],
        SUMMARY[0],
        EXPERIENCE[0][4][0],
        RATIONALE,
        VERDICT_TEXT,
    ]


def test_the_fixture_run_writes_a_valid_results_file_with_no_text(tmp_path: Path) -> None:
    clock = Clock()
    model = ScriptedModel(clock)
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    out = tmp_path / "eval" / "latest.json"

    results = _evaluate(_rig(model, clock), corpus)
    harness.write_results(results, out)

    text = out.read_text(encoding="utf-8")
    assert "\r\n" not in text
    stored = EvalResults.model_validate_json(text)
    assert stored == results
    for sentinel in _sentinels():
        assert sentinel not in text
    assert stored.corpus_size == MIN_CORPUS_SIZE
    assert stored.scored_offers == MIN_CORPUS_SIZE
    assert {line.offer_id for line in stored.offers} == {entry.offer_id for entry in corpus}
    assert stored.baseline.aggregate > 0
    assert stored.ensemble.aggregate > 0
    assert stored.ensemble_fallbacks == 0
    assert (stored.ensemble_errors, stored.baseline_errors) == (0, 0)
    assert (stored.baseline_unscored, stored.ensemble_unscored) == (0, 0)
    assert stored.scorer_is_judge is True
    assert stored.cv_version == 1
    assert stored.corpus_fingerprint == corpus_fingerprint([entry.offer_id for entry in corpus])
    assert stored.fallback_used_count == 0
    assert stored.baseline.latency_median_ms == 5_000
    # generation with the Ensemble on: the baseline, then the run and its Judge's 61 s
    assert stored.ensemble.latency_median_ms == 66_000
    assert stored.ensemble.latency_p95_ms == 66_000
    assert stored.slow_path_count == 3 * MIN_CORPUS_SIZE  # the Ensemble's Judge, then 2 scorings
    assert stored.models["JUDGE"] == "lmstudio:" + load_model_config().rows["JUDGE"].model
    assert model.roles.count(LlmRole.CV_ADAPTER.value) == MIN_CORPUS_SIZE
    for role in ADAPTER_ROLES.values():
        assert model.roles.count(role.value) == MIN_CORPUS_SIZE

    # A baseline 10 higher on the 0-100 scale puts the latest run under 90 % of it.
    baseline = tmp_path / "eval" / "baseline.json"
    higher = stored.ensemble.model_copy(update={"aggregate": stored.ensemble.aggregate + 10})
    harness.write_results(stored.model_copy(update={"ensemble": higher}), baseline)
    assert stored.ensemble.aggregate < 0.9 * higher.aggregate
    lines: list[str] = []
    assert gate.run_gate(baseline, out, say=lines.append) == 1
    [failure] = [line for line in lines if "FAIL" in line]
    assert "[aggregate_floor]" in failure
    assert "90 %" in failure


def test_both_arms_are_shown_to_the_judge_under_the_same_label(tmp_path: Path) -> None:
    clock = Clock()
    seen: list[list[EnsembleAdapter]] = []

    def judge(messages: Sequence[ChatMessage]) -> str:
        adapters = judged_adapters(messages)
        seen.append(adapters)
        return decision_for(adapters).model_dump_json()

    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))

    harness.run_offer(_rig(ScriptedModel(clock, {JUDGE: judge}), clock), corpus[0], 1)

    # the Ensemble's own Judge call on its three survivors, then one scoring call per arm
    assert len(seen) == 3
    assert sorted(seen[0]) == sorted(EnsembleAdapter)
    assert seen[1:] == [[harness.SCORED_AS], [harness.SCORED_AS]]


def test_an_unusable_baseline_scores_zero_and_a_winnerless_ensemble_falls_back(
    tmp_path: Path,
) -> None:
    clock = Clock()
    french = french_document().model_dump_json()
    replies: dict[str, Reply] = {LlmRole.CV_ADAPTER.value: lambda _: french}
    replies.update({role.value: (lambda _: french) for role in ADAPTER_ROLES.values()})
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock, replies), clock)

    outcome = harness.run_offer(rig, corpus[0], 1)

    assert outcome.baseline is not None and outcome.baseline.aggregate == 0
    assert outcome.ensemble_fallback is True
    assert outcome.ensemble == outcome.baseline


def _down(_: Sequence[ChatMessage]) -> str:
    raise LlmUnavailable("model not loaded")


def _with_ensemble(rig: Any, ensemble: object, clock: Clock) -> Any:  # noqa: ANN401
    return harness.Rig(
        stage=rig.stage,
        source=rig.source,
        ensemble=ensemble,
        judge=rig.judge,
        cv=rig.cv,
        required_claims=rig.required_claims,
        clock=clock,
    )


class Crashing:
    def run(self, offer: object) -> object:
        raise RuntimeError("graph failed")


def test_a_baseline_whose_model_is_down_is_unscored_not_zero(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock, {LlmRole.CV_ADAPTER.value: _down}), clock)

    outcome = harness.run_offer(rig, corpus[0], 1)

    assert outcome.baseline is None
    assert outcome.baseline_error is False  # a model failure, not an error
    assert outcome.ensemble is not None and outcome.ensemble.aggregate > 0
    assert outcome.scored is False


def test_both_arms_failing_on_infrastructure_leave_the_offer_unscored(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock, {LlmRole.CV_ADAPTER.value: _down}), clock)
    lines: list[str] = []

    outcome = harness.run_offer(
        _with_ensemble(rig, Crashing(), clock), corpus[0], 1, say=lines.append
    )

    assert (outcome.baseline, outcome.ensemble) == (None, None)
    assert outcome.ensemble_error is True
    assert outcome.scored is False


def test_an_unexpected_baseline_error_is_counted_and_unscored(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock), clock)

    class Broken:
        def __getattr__(self, name: str) -> object:
            return getattr(rig.stage, name)

        def gated_attempt(self, *args: object) -> object:
            raise KeyError("bug")

    broken = harness.Rig(
        stage=Broken(),
        source=rig.source,
        ensemble=rig.ensemble,
        judge=rig.judge,
        cv=rig.cv,
        required_claims=rig.required_claims,
        clock=clock,
    )

    outcome = harness.run_offer(broken, corpus[0], 1)

    assert outcome.baseline_error is True
    assert outcome.baseline is None


def test_a_crashed_ensemble_run_is_an_error_and_ships_the_baseline(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock), clock)
    lines: list[str] = []

    outcome = harness.run_offer(
        _with_ensemble(rig, Crashing(), clock), corpus[0], 1, say=lines.append
    )

    assert outcome.ensemble_error is True
    assert outcome.ensemble_fallback is False  # counted apart from the fallbacks
    assert outcome.ensemble == outcome.baseline
    assert lines == [
        f"  offer 1 {corpus[0].offer_id}: the Ensemble raised RuntimeError; counted as an "
        "error, the baseline ships"
    ]


def test_a_winner_missing_from_the_survivors_is_an_error(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock), clock)

    class Inconsistent:
        def run(self, offer: object) -> object:
            run = EnsembleRun()
            object.__setattr__(run, "decision", decision_for([EnsembleAdapter.ATS]))
            return run

    outcome = harness.run_offer(
        _with_ensemble(rig, Inconsistent(), clock), corpus[0], 1, say=lambda _: None
    )

    assert outcome.ensemble_error is True


def test_a_cost_cap_refusal_of_the_baseline_aborts_the_run(tmp_path: Path) -> None:
    clock = Clock()

    def capped(_: Sequence[ChatMessage]) -> str:
        raise CostCapExceeded(month_to_date=1, projection=2, cap=2)

    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock, {LlmRole.CV_ADAPTER.value: capped}), clock)

    with pytest.raises(harness.CostCapAbort):
        _evaluate(rig, corpus)


def test_a_cost_cap_refusal_of_the_scoring_judge_aborts_the_run(tmp_path: Path) -> None:
    clock = Clock()

    def judge(messages: Sequence[ChatMessage]) -> str:
        adapters = judged_adapters(messages)
        if len(adapters) == 1:
            raise CostCapExceeded(month_to_date=1, projection=2, cap=2)
        return decision_for(adapters).model_dump_json()

    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock, {JUDGE: judge}), clock)

    with pytest.raises(harness.CostCapAbort):
        harness.run_offer(rig, corpus[0], 1)


def test_a_cost_cap_refusal_inside_the_ensemble_aborts_the_run(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock), clock)

    class Capped:
        def run(self, offer: object) -> EnsembleRun:
            dropped = DroppedNode(adapter=EnsembleAdapter.ATS, reason="CostCapExceeded")
            return EnsembleRun(dropped=(dropped,))

    with pytest.raises(harness.CostCapAbort):
        harness.run_offer(_with_ensemble(rig, Capped(), clock), corpus[0], 1)


def test_fewer_than_ten_offers_scored_refuses_to_make_results(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    calls: list[int] = []

    def first_down(messages: Sequence[ChatMessage]) -> str:
        calls.append(1)
        if len(calls) == 1:  # the first offer's baseline only: 9 offers scored on both arms
            return _down(messages)
        clock.now += ADAPTER_STEP_S
        return adapted_document().model_dump_json()

    rig = _rig(ScriptedModel(clock, {LlmRole.CV_ADAPTER.value: first_down}), clock)

    with pytest.raises(ValidationError, match="scored_offers"):
        _evaluate(rig, corpus)


def test_model_names_out_of_pattern_are_refused_before_any_call(tmp_path: Path) -> None:
    clock = Clock()
    model = ScriptedModel(clock)
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))

    with pytest.raises(ValidationError):
        harness.evaluate(
            _rig(model, clock),
            corpus,
            platform="windows",
            models={"JUDGE": "a model name with spaces"},
            config_hashes=harness.tracked_hashes(),
        )
    assert model.roles == []


def test_a_judge_that_fails_leaves_the_offer_unscored(tmp_path: Path) -> None:
    clock = Clock()
    calls: list[int] = []

    def judge(messages: Sequence[ChatMessage]) -> str:
        adapters = judged_adapters(messages)
        calls.append(len(adapters))
        if len(adapters) == 1:
            raise LlmUnavailable("judge down")
        return decision_for(adapters).model_dump_json()

    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    rig = _rig(ScriptedModel(clock, {JUDGE: judge}), clock)

    outcome = harness.run_offer(rig, corpus[0], 1)

    assert outcome.baseline is None
    assert outcome.ensemble is None
    assert outcome.scored is False


def test_a_judge_scoring_another_candidate_is_unscored() -> None:
    class WrongPick:
        def complete(
            self,
            role: LlmRole,
            messages: Sequence[ChatMessage],
            schema: type[BaseModel],
            timeout_s: float,
            *,
            run_key: str | None = None,
        ) -> BaseModel:
            return decision_for([EnsembleAdapter.ATS])

    judge = harness.gateway_judge(WrongPick(), 30.0)
    inputs = harness.AdaptInputs.of(
        harness.corpus_offer(
            harness.CorpusEntry("0" * 16, harness.CorpusOffer.model_validate(_offer_text(0))), 1
        ),
        target_language="en",
        cv=cv_version(),
    )

    assert judge(inputs, adapted_document(), "1" * 16) is None


# --------------------------------------------------------------------------- the corpus


def test_a_corpus_of_seven_offers_is_refused_with_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = _corpus(tmp_path / "corpus", count=7)

    assert harness.main(["--corpus", str(corpus)]) == 2

    err = capsys.readouterr().err
    assert "at least 10 offers" in err
    assert "holds 7 offers" in err


def test_a_missing_corpus_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(harness.CorpusError, match="no corpus directory"):
        harness.load_corpus(tmp_path / "absent")


def test_a_malformed_corpus_file_is_named_without_its_text(tmp_path: Path) -> None:
    corpus = _corpus(tmp_path / "corpus")
    (corpus / "offer-03.json").write_text(
        json.dumps({"title": "SECRET POSTING TITLE", "company": "X", "description": "Y"}),
        encoding="utf-8",
    )

    with pytest.raises(harness.CorpusError) as caught:
        harness.load_corpus(corpus)

    assert "offer-03.json" in str(caught.value)
    assert "target_language" in str(caught.value)
    assert "SECRET POSTING" not in str(caught.value)


def test_a_duplicate_corpus_file_is_refused(tmp_path: Path) -> None:
    corpus = _corpus(tmp_path / "corpus")
    (corpus / "zz-copy.json").write_bytes((corpus / "offer-02.json").read_bytes())

    with pytest.raises(harness.CorpusError, match="zz-copy.json duplicates offer-02.json"):
        harness.load_corpus(corpus)


def test_an_unreadable_corpus_entry_is_a_corpus_error_with_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = _corpus(tmp_path / "corpus")
    (corpus / "folder.json").mkdir()

    with pytest.raises(harness.CorpusError, match="folder.json could not be read"):
        harness.load_corpus(corpus)
    assert harness.main(["--corpus", str(corpus)]) == 2
    assert "folder.json" in capsys.readouterr().err


def test_an_offers_id_is_its_content_hash_whatever_the_line_endings(tmp_path: Path) -> None:
    lf, crlf = tmp_path / "lf", tmp_path / "crlf"
    lf.mkdir()
    crlf.mkdir()
    for index in range(MIN_CORPUS_SIZE):
        body = json.dumps(_offer_text(index), indent=2)
        (lf / f"{index:02d}.json").write_bytes(body.encode())
        (crlf / f"{index:02d}.json").write_bytes(body.replace("\n", "\r\n").encode())

    ids = [entry.offer_id for entry in harness.load_corpus(lf)]

    assert ids == [entry.offer_id for entry in harness.load_corpus(crlf)]
    assert len(set(ids)) == MIN_CORPUS_SIZE
    offer = harness.corpus_offer(harness.load_corpus(lf)[0], 1)
    assert offer.id == harness.corpus_offer(harness.load_corpus(crlf)[0], 1).id
    assert offer.hydration == "pasted"


# --------------------------------------------------------------------------- the small parts


def test_the_counter_counts_slow_and_fallback_gateway_calls_only() -> None:
    counter = harness.GatewayCounter()
    observability.configure(counter)

    observability.emit("gateway.completed", component="gateway", payload={"slow_path": True})
    observability.emit("gateway.completed", component="gateway", payload={"fallback_used": True})
    observability.emit("gateway.failed", component="gateway", payload={"fallback_used": False})
    observability.emit("ensemble.completed", component="ensemble", payload={"slow_path": True})

    assert (counter.slow_path, counter.fallback_used) == (1, 1)


@pytest.mark.parametrize(
    ("name", "platform"), [("darwin", "macos"), ("win32", "windows"), ("linux", "linux")]
)
def test_the_platform_names_which_target_applies(name: str, platform: str) -> None:
    assert harness.platform_of(name) == platform


def test_each_evaluated_role_is_described_by_provider_and_model() -> None:
    routing = load_model_config()
    models = harness.models_of(routing)

    assert set(models) == {role.value for role in harness.EVALUATED_ROLES}
    row = routing.rows["JUDGE"].model_copy(
        update={"provider": Provider.OPENAI_COMPATIBLE, "endpoint": "acme"}
    )
    assert harness.describe_row(row) == f"openai_compatible/acme:{row.model}"
    assert isinstance(routing, ModelConfig)


def test_the_ledger_adds_this_runs_spend_to_the_stored_month_and_writes_nothing() -> None:
    stored = InMemoryLedger(seed={"2026-10": 700})
    ledger = harness.EvalLedger(stored)
    entry = CostEntry(
        occurred_at=datetime(2026, 10, 3, tzinfo=UTC),
        month="2026-10",
        role="JUDGE",
        run_key="1" * 16,
        cost_micro_eur=1500,
    )

    ledger.record(entry)
    ledger.record_cache_hit("JUDGE", "a", "b")

    assert ledger.month_to_date("2026-10") == 700 + 1500
    assert ledger.month_to_date("2026-09") == 0
    assert stored.entries == []  # nothing reaches the app's ledger
    assert stored.cache_hits == []
    # the breakdown is the stored one only: it feeds the app's cost report, never shown here,
    # while the cap check reads month_to_date, which includes this run
    assert ledger.breakdown("2026-10") == stored.breakdown("2026-10")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://host.docker.internal:1234", "http://localhost:1234"),
        ("http://host.docker.internal", "http://localhost"),
        ("http://127.0.0.1:1234", "http://127.0.0.1:1234"),
    ],
)
def test_container_urls_are_read_from_the_host(url: str, expected: str) -> None:
    assert harness.host_side(url) == expected


def test_the_summary_lines_hold_numbers_only(tmp_path: Path) -> None:
    clock = Clock()
    corpus = harness.load_corpus(_corpus(tmp_path / "corpus"))
    results = _evaluate(_rig(ScriptedModel(clock), clock), corpus)

    harness._progress(len(corpus))(1, results_outcome(results))  # to the console, numbers only
    lines = harness.summary_lines(results, tmp_path / "latest.json")

    assert lines[0].startswith(f"scored {MIN_CORPUS_SIZE} of {MIN_CORPUS_SIZE} offers")
    for sentinel in _sentinels():
        assert all(sentinel not in line for line in lines)


def results_outcome(results: EvalResults) -> OfferOutcome:
    line = results.offers[0]
    return OfferOutcome(
        offer_id=line.offer_id,
        baseline=None,
        ensemble=results.ensemble.criteria,
        baseline_ms=line.baseline_ms,
        ensemble_ms=line.ensemble_ms,
        ensemble_fallback=True,
    )
