"""The Ensemble evaluation (story 4.7): scores, the summary, the results file and the gate rules."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from propulse.domain import evaluation
from propulse.domain.ensemble import EnsembleAdapter, JudgeScoreline, section_header_regularity
from propulse.domain.evaluation import (
    AGGREGATE_FLOOR,
    HARNESS_VERSION,
    MIN_CORPUS_SIZE,
    RULE_AGGREGATE,
    RULE_CORPUS,
    RULE_HARNESS,
    RULE_LATENCY_MEDIAN,
    RULE_LATENCY_P95,
    RULE_STALE,
    WEIGHTING_KEY,
    WEIGHTS,
    ZERO,
    CriterionScores,
    EvalResults,
    GateFailure,
    NothingScoredError,
    OfferOutcome,
    check_identity,
    corpus_fingerprint,
    criterion_scores,
    gate_failures,
    honesty_warning,
    median_ms,
    p95_ms,
    summarise,
    weighting_hash,
)
from tests.fixtures.cv.persona import faithful_document

NOW = datetime(2026, 10, 3, 12, 0, tzinfo=UTC)
HASHES = {"propulse/ensemble/prompts/judge.md": "a" * 16, WEIGHTING_KEY: weighting_hash()}
MODELS = {"JUDGE": "lmstudio:openai/gpt-oss-20b"}


def _scores(value: float) -> CriterionScores:
    return CriterionScores(
        keyword_recall=value,
        section_header_regularity=value,
        narrative_coherence=value,
        tone_alignment=value,
    )


def _outcome(
    index: int,
    baseline: float | None = 70,
    ensemble: float | None = 80,
    *,
    baseline_ms: int = 40_000,
    ensemble_ms: int = 100_000,
    fallback: bool = False,
) -> OfferOutcome:
    return OfferOutcome(
        offer_id=f"{index:016x}",
        baseline=None if baseline is None else _scores(baseline),
        ensemble=None if ensemble is None else _scores(ensemble),
        baseline_ms=baseline_ms,
        ensemble_ms=ensemble_ms,
        ensemble_fallback=fallback,
    )


def _results(
    aggregate: float = 80,
    *,
    platform: str = "windows",
    median: int = 100_000,
    hashes: dict[str, str] | None = None,
) -> EvalResults:
    outcomes = [_outcome(i, ensemble=aggregate, ensemble_ms=median) for i in range(MIN_CORPUS_SIZE)]
    return summarise(
        outcomes,
        recorded_at=NOW,
        platform=platform,  # type: ignore[arg-type]
        models=MODELS,
        config_hashes=HASHES if hashes is None else hashes,
        slow_path_count=0,
        fallback_used_count=0,
        cv_version=1,
    )


def test_an_aggregate_is_the_weighted_mean_of_the_four_criteria() -> None:
    scores = CriterionScores(
        keyword_recall=80, section_header_regularity=100, narrative_coherence=60, tone_alignment=40
    )

    assert set(WEIGHTS) == {
        "keyword_recall",
        "section_header_regularity",
        "narrative_coherence",
        "tone_alignment",
    }
    assert scores.aggregate == 70


def test_a_usable_output_takes_the_judges_three_and_the_computed_regularity() -> None:
    cv = faithful_document()
    line = JudgeScoreline(
        adapter=EnsembleAdapter.BALANCED,
        keyword_recall=81,
        narrative_coherence=72,
        tone_alignment=63,
        verdict="It reads well.",
    )

    scores = criterion_scores(line, cv, usable=True)

    assert scores.keyword_recall == 81
    assert scores.narrative_coherence == 72
    assert scores.tone_alignment == 63
    assert scores.section_header_regularity == section_header_regularity(cv)


def test_an_output_failing_a_blocking_gate_scores_zero() -> None:
    line = JudgeScoreline(
        adapter=EnsembleAdapter.BALANCED,
        keyword_recall=99,
        narrative_coherence=99,
        tone_alignment=99,
        verdict="It reads well.",
    )

    assert criterion_scores(line, faithful_document(), usable=False) == ZERO
    assert ZERO.aggregate == 0


def test_percentiles_by_nearest_rank() -> None:
    values = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]

    assert median_ms(values) == 55
    assert p95_ms(values) == 100
    assert p95_ms([5]) == 5
    with pytest.raises(ValueError, match="no duration"):
        median_ms([])
    with pytest.raises(ValueError, match="no duration"):
        p95_ms([])


def test_the_summary_compares_the_offers_scored_on_both_arms() -> None:
    outcomes = [
        _outcome(0, 60, 80),
        _outcome(1, 80, 60),
        _outcome(2, 70, 70, fallback=True),
        _outcome(3, None, 90),  # unscored: out of the comparison, its latency kept
        *(_outcome(i, 50, 90) for i in range(4, 11)),
    ]

    results = summarise(
        outcomes,
        recorded_at=NOW,
        platform="macos",
        models=MODELS,
        config_hashes=HASHES,
        slow_path_count=2,
        fallback_used_count=0,
        cv_version=1,
    )

    assert results.harness_version == HARNESS_VERSION
    assert results.corpus_size == 11
    assert results.scored_offers == 10
    assert len(results.offers) == 11
    assert results.offers[3].baseline_aggregate is None
    assert results.baseline_unscored == 1
    assert results.ensemble_unscored == 0
    assert results.baseline.aggregate == pytest.approx((60 + 80 + 70 + 7 * 50) / 10)
    assert results.ensemble.aggregate == pytest.approx((80 + 60 + 70 + 7 * 90) / 10)
    assert results.ensemble_win_rate == pytest.approx(8 / 10)  # a tie is not a win
    assert results.ensemble_fallbacks == 1
    assert results.scorer_is_judge is True
    assert results.cv_version == 1
    assert results.corpus_fingerprint == corpus_fingerprint([f"{i:016x}" for i in range(11)])
    assert results.slow_path_count == 2
    assert results.ensemble.latency_median_ms == 100_000
    assert results.baseline.latency_p95_ms == 40_000


def test_nothing_scored_on_both_arms_is_refused() -> None:
    outcomes = [_outcome(i, None, 80) for i in range(MIN_CORPUS_SIZE)]

    with pytest.raises(NothingScoredError):
        summarise(
            outcomes,
            recorded_at=NOW,
            platform="windows",
            models=MODELS,
            config_hashes=HASHES,
            slow_path_count=0,
            fallback_used_count=0,
            cv_version=1,
        )


def test_a_corpus_below_ten_offers_cannot_make_a_results_file() -> None:
    with pytest.raises(ValidationError, match="corpus_size"):
        summarise(
            [_outcome(i) for i in range(7)],
            recorded_at=NOW,
            platform="windows",
            models=MODELS,
            config_hashes=HASHES,
            slow_path_count=0,
            fallback_used_count=0,
            cv_version=1,
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("models", {"JUDGE": "a posting's sentence, with spaces"}),
        ("config_hashes", {"judge.md": "not a hash"}),
        ("platform", "solaris"),
        ("unexpected", "anything"),
    ],
)
def test_the_results_file_refuses_free_text(field: str, value: object) -> None:
    data = _results().model_dump(mode="json")
    data[field] = value

    with pytest.raises(ValidationError):
        EvalResults.model_validate(data)


def test_an_offer_id_must_be_a_hash() -> None:
    with pytest.raises(ValidationError):
        OfferOutcome.model_validate(
            {**_outcome(0).model_dump(), "offer_id": "Senior Architect at Acme"}
        )


def test_the_results_round_trip_through_json() -> None:
    results = _results()

    assert EvalResults.model_validate_json(results.model_dump_json()) == results


def test_a_change_to_the_weights_changes_the_weighting_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = weighting_hash()
    assert before == weighting_hash()

    monkeypatch.setattr(evaluation, "WEIGHTS", {**WEIGHTS, "keyword_recall": 2})

    assert weighting_hash() != before


def test_fewer_than_ten_offers_scored_on_both_arms_cannot_make_a_results_file() -> None:
    outcomes = [_outcome(i) for i in range(8)] + [_outcome(i, None, 80) for i in range(8, 12)]

    with pytest.raises(ValidationError, match="scored_offers"):
        summarise(
            outcomes,
            recorded_at=NOW,
            platform="windows",
            models=MODELS,
            config_hashes=HASHES,
            slow_path_count=0,
            fallback_used_count=0,
            cv_version=1,
        )


def test_the_counts_must_agree_with_the_offers() -> None:
    data = _results().model_dump(mode="json")

    with pytest.raises(ValidationError, match="corpus_size must equal"):
        EvalResults.model_validate({**data, "corpus_size": 11})
    with pytest.raises(ValidationError, match="cannot exceed"):
        EvalResults.model_validate({**data, "scored_offers": 11})


def test_the_errors_and_the_fallbacks_are_counted_apart() -> None:
    outcomes = [_outcome(i) for i in range(MIN_CORPUS_SIZE)]
    outcomes[0] = outcomes[0].model_copy(update={"ensemble_error": True})
    outcomes[1] = outcomes[1].model_copy(update={"ensemble_fallback": True})
    outcomes[2] = outcomes[2].model_copy(update={"baseline_error": True})

    results = summarise(
        outcomes,
        recorded_at=NOW,
        platform="windows",
        models=MODELS,
        config_hashes=HASHES,
        slow_path_count=3,
        fallback_used_count=4,
        cv_version=2,
    )

    assert (results.ensemble_errors, results.ensemble_fallbacks) == (1, 1)
    assert results.baseline_errors == 1
    assert (results.slow_path_count, results.fallback_used_count) == (3, 4)
    assert results.cv_version == 2


def test_identity_out_of_the_results_patterns_is_refused_before_any_call() -> None:
    check_identity(MODELS, HASHES)
    with pytest.raises(ValidationError):
        check_identity({"JUDGE": "a model name with spaces"}, HASHES)
    with pytest.raises(ValidationError):
        check_identity(MODELS, {"judge.md": "not-a-hash"})


def test_the_corpus_fingerprint_ignores_order() -> None:
    assert corpus_fingerprint(["b" * 16, "a" * 16]) == corpus_fingerprint(["a" * 16, "b" * 16])
    assert corpus_fingerprint(["a" * 16]) != corpus_fingerprint(["b" * 16])


def test_the_honesty_warning_fires_when_the_ensemble_does_not_win() -> None:
    assert honesty_warning(_results(80)) is None  # the baseline arm scores 70
    warning = honesty_warning(_results(70))
    assert warning is not None
    assert "PROPULSE_ENSEMBLE off" in warning
    assert "ADR-0001" in warning


# --------------------------------------------------------------------------- the gate rules


def _rules(failures: tuple[GateFailure, ...]) -> list[str]:
    return [failure.rule for failure in failures]


def test_no_failure_when_everything_holds() -> None:
    assert gate_failures(_results(80), _results(80), HASHES) == ()


def test_a_regression_below_ninety_percent_names_the_rule() -> None:
    failures = gate_failures(_results(80), _results(80 * 0.85), HASHES)

    assert _rules(failures) == [RULE_AGGREGATE]
    assert "90 %" in failures[0].message
    assert AGGREGATE_FLOOR == 0.9


def test_within_ninety_percent_passes() -> None:
    assert gate_failures(_results(80), _results(80 * 0.93), HASHES) == ()


def test_a_windows_median_over_its_target_names_the_latency_target() -> None:
    failures = gate_failures(_results(), _results(median=140_000), HASHES)

    assert _rules(failures) == [RULE_LATENCY_MEDIAN]
    assert "latency target" in failures[0].message
    assert "140 s" in failures[0].message


def test_the_macos_target_is_ninety_seconds() -> None:
    assert gate_failures(None, _results(platform="macos", median=90_000), HASHES) == ()
    failures = gate_failures(None, _results(platform="macos", median=95_000), HASHES)
    assert _rules(failures) == [RULE_LATENCY_MEDIAN]


def test_a_p95_over_twice_the_median_breaks_the_latency_target() -> None:
    outcomes = [_outcome(i, ensemble_ms=40_000) for i in range(9)]
    outcomes.append(_outcome(9, ensemble_ms=110_000))
    latest = summarise(
        outcomes,
        recorded_at=NOW,
        platform="windows",
        models=MODELS,
        config_hashes=HASHES,
        slow_path_count=0,
        fallback_used_count=0,
        cv_version=1,
    )

    failures = gate_failures(None, latest, HASHES)

    assert _rules(failures) == [RULE_LATENCY_P95]
    assert "latency target" in failures[0].message


def test_a_platform_without_a_target_fails_the_latency_rule() -> None:
    failures = gate_failures(None, _results(platform="linux"), HASHES)

    assert _rules(failures) == [RULE_LATENCY_MEDIAN]
    assert "no latency target" in failures[0].message


def test_a_prompt_changed_after_the_latest_run_makes_it_stale() -> None:
    current = {**HASHES, "propulse/ensemble/prompts/judge.md": "b" * 16}

    failures = gate_failures(_results(), _results(), current)

    assert _rules(failures) == [RULE_STALE]
    assert "re-run the evaluation" in failures[0].message
    assert "judge.md" in failures[0].message


def test_a_new_prompt_file_makes_it_stale_too() -> None:
    current = {**HASHES, "propulse/ensemble/prompts/new.md": "c" * 16}

    assert _rules(gate_failures(None, _results(), current)) == [RULE_STALE]


def test_different_harness_versions_are_never_compared() -> None:
    baseline = _results().model_copy(update={"harness_version": HARNESS_VERSION + 1})

    failures = gate_failures(baseline, _results(10), HASHES)

    assert _rules(failures) == [RULE_HARNESS]


def test_latest_from_another_harness_version_fails() -> None:
    latest = _results().model_copy(update={"harness_version": HARNESS_VERSION + 1})

    failures = gate_failures(None, latest, HASHES)

    assert _rules(failures) == [RULE_HARNESS]
    assert "re-run the evaluation" in failures[0].message


def test_a_different_corpus_is_never_compared() -> None:
    latest = _results(10).model_copy(update={"corpus_fingerprint": "f" * 16})

    failures = gate_failures(_results(80), latest, HASHES)

    assert _rules(failures) == [RULE_CORPUS]


def test_every_broken_rule_is_named() -> None:
    current = {**HASHES, WEIGHTING_KEY: "d" * 16}

    failures = gate_failures(_results(80), _results(10, median=200_000), current)

    assert _rules(failures) == [RULE_AGGREGATE, RULE_LATENCY_MEDIAN, RULE_STALE]
