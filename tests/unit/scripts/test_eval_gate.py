"""The Ensemble's regression gate script (story 4.7): files, notices and exit codes."""

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

from propulse.config.evaluation import tracked_hashes
from propulse.domain.evaluation import (
    MIN_CORPUS_SIZE,
    CriterionScores,
    EvalResults,
    OfferOutcome,
    summarise,
)

GATE_PATH = Path(__file__).resolve().parents[3] / "scripts" / "eval_gate.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("eval_gate", GATE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gate = _load()


def _scores(value: float) -> CriterionScores:
    return CriterionScores.model_validate(
        dict.fromkeys(
            (
                "keyword_recall",
                "section_header_regularity",
                "narrative_coherence",
                "tone_alignment",
            ),
            value,
        )
    )


def _results(aggregate: float, median_ms: int = 100_000) -> EvalResults:
    outcomes = [
        OfferOutcome(
            offer_id=f"{index:016x}",
            baseline=_scores(60),
            ensemble=_scores(aggregate),
            baseline_ms=40_000,
            ensemble_ms=median_ms,
        )
        for index in range(MIN_CORPUS_SIZE)
    ]
    return summarise(
        outcomes,
        recorded_at=datetime(2026, 10, 3, tzinfo=UTC),
        platform="windows",
        models={"JUDGE": "lmstudio:openai/gpt-oss-20b"},
        config_hashes=tracked_hashes(),
        slow_path_count=0,
        fallback_used_count=0,
        cv_version=1,
    )


def _write(path: Path, results: EvalResults) -> Path:
    path.write_text(results.model_dump_json(indent=2), encoding="utf-8")
    return path


def _run(baseline: Path, latest: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = gate.run_gate(baseline, latest, say=lines.append)
    return code, lines


def test_no_evaluation_yet_passes_with_a_notice(tmp_path: Path) -> None:
    code, lines = _run(tmp_path / "baseline.json", tmp_path / "latest.json")

    assert code == 0
    assert lines == [gate.NO_EVALUATION]
    assert "no evaluation recorded yet" in lines[0]


def test_the_committed_repository_state_passes() -> None:
    root = GATE_PATH.parents[1]

    assert (
        gate.main([str(root / "eval" / "baseline.json"), str(root / "eval" / "latest.json")]) == 0
    )


def test_a_regression_exits_1_naming_the_ninety_percent_rule(tmp_path: Path) -> None:
    baseline = _write(tmp_path / "baseline.json", _results(80))
    latest = _write(tmp_path / "latest.json", _results(80 * 0.85))

    code, lines = _run(baseline, latest)

    assert code == 1
    assert len(lines) == 1
    assert lines[0].startswith("eval gate: FAIL [aggregate_floor]")
    assert "90 %" in lines[0]


def test_within_ninety_percent_passes(tmp_path: Path) -> None:
    baseline = _write(tmp_path / "baseline.json", _results(80))
    latest = _write(tmp_path / "latest.json", _results(80 * 0.93))

    code, lines = _run(baseline, latest)

    assert code == 0
    assert lines[-1].startswith("eval gate: pass")


def test_a_latency_breach_exits_1_naming_the_latency_target(tmp_path: Path) -> None:
    baseline = _write(tmp_path / "baseline.json", _results(80))
    latest = _write(tmp_path / "latest.json", _results(80, median_ms=140_000))

    code, lines = _run(baseline, latest)

    assert code == 1
    assert "[latency_median]" in lines[0]
    assert "latency target" in lines[0]


def test_stale_results_ask_for_a_new_run(tmp_path: Path) -> None:
    stale = _results(80).model_copy(
        update={"config_hashes": {**tracked_hashes(), "weighting": "0" * 16}}
    )
    latest = _write(tmp_path / "latest.json", stale)

    code, lines = _run(tmp_path / "baseline.json", latest)

    assert code == 1
    assert lines[0] == gate.NO_BASELINE
    assert "re-run the evaluation" in lines[1]


def test_a_baseline_without_latest_fails(tmp_path: Path) -> None:
    baseline = _write(tmp_path / "baseline.json", _results(80))

    code, lines = _run(baseline, tmp_path / "latest.json")

    assert code == 1
    assert "[missing]" in lines[0]


def test_latest_alone_is_checked_for_latency_and_freshness(tmp_path: Path) -> None:
    latest = _write(tmp_path / "latest.json", _results(80))

    code, lines = _run(tmp_path / "baseline.json", latest)

    assert code == 0
    assert lines[0] == gate.NO_BASELINE


def test_an_unreadable_file_fails_naming_it_without_its_content(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    latest.write_text(json.dumps({"offer_text": "SECRET POSTING"}), encoding="utf-8")

    code, lines = _run(tmp_path / "baseline.json", latest)

    assert code == 1
    assert "[unreadable]" in lines[0]
    assert "latest.json" in lines[0]
    assert "SECRET POSTING" not in lines[0]


def test_a_directory_in_place_of_a_file_is_unreadable(tmp_path: Path) -> None:
    latest = tmp_path / "latest.json"
    latest.mkdir()

    code, lines = _run(tmp_path / "baseline.json", latest)

    assert code == 1
    assert "could not be read" in lines[0]


def test_an_ensemble_not_beating_its_baseline_arm_warns_without_failing(tmp_path: Path) -> None:
    latest = _write(tmp_path / "latest.json", _results(55))  # the baseline arm scores 60

    code, lines = _run(tmp_path / "baseline.json", latest)

    assert code == 0
    [warning] = [line for line in lines if "WARNING" in line]
    assert "keep PROPULSE_ENSEMBLE off" in warning
    assert "ADR-0001" in warning


def test_tracked_files_that_cannot_be_hashed_fail_as_unreadable(tmp_path: Path) -> None:
    latest = _write(tmp_path / "latest.json", _results(80))

    def broken() -> dict[str, str]:
        raise FileNotFoundError("propulse/ensemble/prompts/judge.md")

    lines: list[str] = []
    code = gate.run_gate(tmp_path / "baseline.json", latest, hashes=broken, say=lines.append)

    assert code == 1
    assert lines[-1].startswith("eval gate: FAIL [unreadable]")


def test_a_baseline_on_another_corpus_fails(tmp_path: Path) -> None:
    other = _results(80).model_copy(update={"corpus_fingerprint": "f" * 16})
    baseline = _write(tmp_path / "baseline.json", other)
    latest = _write(tmp_path / "latest.json", _results(80))

    code, lines = _run(baseline, latest)

    assert code == 1
    assert any("[corpus_changed]" in line for line in lines)


def test_a_results_file_with_too_few_scored_offers_is_unreadable(tmp_path: Path) -> None:
    data = json.loads(_results(80).model_dump_json())
    latest = tmp_path / "latest.json"
    latest.write_text(json.dumps({**data, "scored_offers": 9}), encoding="utf-8")

    code, lines = _run(tmp_path / "baseline.json", latest)

    assert code == 1
    assert "[unreadable]" in lines[0]
    assert "scored_offers" in lines[0]
