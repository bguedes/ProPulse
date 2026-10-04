"""The Ensemble's regression gate (story 4.7): compare the latest evaluation with the baseline.

CI runs it on the committed files and never calls a model::

    uv run python scripts/eval_gate.py eval/baseline.json eval/latest.json

It exits 1, naming each failed rule, when:

- ``aggregate_floor``: the Ensemble aggregate is below 90 % of the baseline file's;
- ``latency_median`` / ``latency_p95``: the Ensemble's median is over the platform's target
  (90 s on macOS, 120 s on Windows), or its P95 over twice its median;
- ``stale``: an Ensemble prompt, the baseline's or the extractor's prompt, the prompt templates,
  a ``models.toml`` row or the weighting changed after the latest results were recorded:
  re-run the evaluation;
- ``harness``: ``latest`` was written by another harness version than this one, or the two
  files by different versions;
- ``corpus_changed``: the two files scored different corpora;
- ``unreadable``: a file (or a tracked file to hash) cannot be read, or a results file is not
  valid (fewer than 10 offers scored on both arms included);
- ``missing``: ``latest`` is missing while a baseline exists.

When the latest run's Ensemble does not beat its baseline arm, a WARNING says so (keep
``PROPULSE_ENSEMBLE`` off and amend ADR-0001): it never fails the gate.

With neither file present it passes with a notice, "no evaluation recorded yet", so CI stays
green until the first run. Without a baseline only the latency and freshness rules apply. The
baseline is never written here: accepting one is a deliberate copy (see ``eval/README.md``).
"""

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Final

from pydantic import ValidationError

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from propulse.config.evaluation import tracked_hashes  # noqa: E402
from propulse.config.models import ModelConfigError  # noqa: E402
from propulse.domain.evaluation import EvalResults, gate_failures, honesty_warning  # noqa: E402

EXIT_PASS: Final = 0
EXIT_FAIL: Final = 1
NO_EVALUATION: Final = "eval gate: no evaluation recorded yet: passing (see eval/README.md)"
NO_BASELINE: Final = "eval gate: no baseline accepted yet: only latency and freshness are checked"


class UnreadableResults(Exception):  # noqa: N818 - a refusal, named for what it is
    """A results file could not be read or is not a valid results file."""


def read_results(path: Path) -> EvalResults:
    """The results file at ``path``.

    Raises:
        UnreadableResults: It cannot be read, or is not a valid results file.
    """
    try:
        return EvalResults.model_validate_json(path.read_bytes())
    except OSError as err:
        raise UnreadableResults(f"{path} could not be read ({type(err).__name__})") from None
    except ValidationError as err:
        fields = sorted({".".join(str(part) for part in item["loc"]) for item in err.errors()})
        raise UnreadableResults(
            f"{path} is not a valid results file (check {', '.join(fields) or 'its JSON'})"
        ) from None


def run_gate(
    baseline_path: Path,
    latest_path: Path,
    *,
    hashes: Callable[[], Mapping[str, str]] = tracked_hashes,
    say: Callable[[str], None] = print,
) -> int:
    """Check ``latest_path`` against ``baseline_path``; report each line through ``say``.

    Returns:
        0 when it passes, 1 when a rule fails or a file is missing or unreadable.
    """
    if not baseline_path.exists() and not latest_path.exists():
        say(NO_EVALUATION)
        return EXIT_PASS
    if not latest_path.exists():
        say(f"eval gate: FAIL [missing] {latest_path} is missing: run the evaluation")
        return EXIT_FAIL
    try:
        latest = read_results(latest_path)
        baseline = read_results(baseline_path) if baseline_path.exists() else None
    except UnreadableResults as err:
        say(f"eval gate: FAIL [unreadable] {err}")
        return EXIT_FAIL
    if baseline is None:
        say(NO_BASELINE)
    warning = honesty_warning(latest)
    if warning is not None:
        say(f"eval gate: WARNING {warning}")
    try:
        current = hashes()
    except (OSError, ModelConfigError) as err:
        say(f"eval gate: FAIL [unreadable] the tracked files could not be hashed: {err}")
        return EXIT_FAIL
    failures = gate_failures(baseline, latest, current)
    for failure in failures:
        say(f"eval gate: FAIL [{failure.rule}] {failure.message}")
    if failures:
        return EXIT_FAIL
    reference = "" if baseline is None else f" (baseline {baseline.ensemble.aggregate:.1f})"
    say(
        f"eval gate: pass: Ensemble aggregate {latest.ensemble.aggregate:.1f}{reference}, "
        f"median {latest.ensemble.latency_median_ms / 1000:g} s on {latest.platform}"
    )
    return EXIT_PASS


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the two paths and run the gate."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("baseline", type=Path, nargs="?", default=ROOT / "eval" / "baseline.json")
    parser.add_argument("latest", type=Path, nargs="?", default=ROOT / "eval" / "latest.json")
    args = parser.parse_args(argv)
    return run_gate(args.baseline, args.latest)


if __name__ == "__main__":
    raise SystemExit(main())
