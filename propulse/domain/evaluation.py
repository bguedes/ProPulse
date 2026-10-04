"""The Ensemble's evaluation (story 4.7): the results file, its aggregation and the CI gate.

The harness (``scripts/eval_ensemble.py``) runs the single-prompt baseline (``AdaptStage``
alone) and the Ensemble over a private corpus of real Offers, then has the Judge score each
arm's output with the same single-candidate ``JUDGE`` call. This module holds what is pure in
that comparison:

- **Per offer and arm**, :func:`criterion_scores`: the Judge's keyword recall, narrative
  coherence and tone alignment, and the deterministic section-header regularity of the CV.
  Factual preservation stays a gate: an output that failed a blocking gate scores 0 on every
  criterion. The arm's aggregate is the :data:`WEIGHTS`-weighted mean of the four criteria
  (equal weights), on the Judge's 0 to 100 scale.
- **Over the corpus**, :func:`summarise`: per arm the criterion means, the aggregate (the mean
  over offers), the latency median and P95; the Ensemble's win rate (offers where its aggregate
  is strictly higher), its fallbacks to the baseline, and the ``slow_path`` call count.
- **The results file**, :class:`EvalResults`: numbers, hashes and model names only. Every
  string field is pattern-bound, so no offer, CV or verdict text can be written into it.
- **The CI gate**, :func:`gate_failures`: the Ensemble aggregate must stay at or above
  :data:`AGGREGATE_FLOOR` of the accepted baseline's, the latency inside the platform's target
  (:data:`LATENCY_TARGETS_MS`, P95 at most :data:`P95_FACTOR` × the median), and the results
  must be newer than the last change to an Ensemble prompt, a ``models.toml`` row or the
  weighting (a comparison of the recorded hashes), written by this harness version, and scored
  on the same corpus as the baseline (:attr:`EvalResults.corpus_fingerprint`).

A known bias, recorded in every file (:attr:`EvalResults.scorer_is_judge`): the Judge that
scores the Ensemble's winner is the model that picked it among three, so the Ensemble's score is
the best of three by the scorer's own taste. A positive result is an upper bound.
"""

import json
import math
import statistics
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import SCORE_MAX, SCORE_MIN, JudgeScoreline, section_header_regularity
from propulse.domain.hashing import short_hash

HARNESS_VERSION: Final = 1
"""Bumped whenever what the harness measures changes; the gate refuses to compare across it."""
MIN_CORPUS_SIZE: Final = 10
AGGREGATE_FLOOR: Final = 0.9
P95_FACTOR: Final = 2.0
MACOS: Final = "macos"
WINDOWS: Final = "windows"
LINUX: Final = "linux"
LATENCY_TARGETS_MS: Final[Mapping[str, int]] = {MACOS: 90_000, WINDOWS: 120_000}
"""The PRD's median end-to-end Ensemble time per platform: 90 s on the M3, 120 s on Windows."""
CRITERIA: Final = (
    "keyword_recall",
    "section_header_regularity",
    "narrative_coherence",
    "tone_alignment",
)
WEIGHTS: Final[Mapping[str, int]] = dict.fromkeys(CRITERIA, 1)
"""Each criterion's weight in an arm's aggregate; its hash is recorded with every run."""
WEIGHTING_KEY: Final = "weighting"
"""The key of the weighting's hash in :attr:`EvalResults.config_hashes`."""

RULE_HARNESS: Final = "harness"
RULE_CORPUS: Final = "corpus_changed"
RULE_AGGREGATE: Final = "aggregate_floor"
RULE_LATENCY_MEDIAN: Final = "latency_median"
RULE_LATENCY_P95: Final = "latency_p95"
RULE_STALE: Final = "stale"

Score = Annotated[float, Field(ge=SCORE_MIN, le=SCORE_MAX, allow_inf_nan=False)]
Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:/@+\-]{1,120}$")]
RoleName = Annotated[str, StringConstraints(pattern=r"^[A-Z_]{1,40}$")]
TrackedName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._/\-]{1,120}$")]
Platform = Literal["macos", "windows", "linux"]
Arm = Literal["baseline", "ensemble"]

_MODEL: Final = ConfigDict(frozen=True, extra="forbid")
_MODELS: Final = TypeAdapter(dict[RoleName, ModelName])
_HASHES: Final = TypeAdapter(dict[TrackedName, Hash])


def check_identity(models: Mapping[str, str], config_hashes: Mapping[str, str]) -> None:
    """Refuse model names or hashes the results file would refuse, before any model call.

    Raises:
        ValidationError: A role, a model name, a tracked name or a hash is out of its pattern.
    """
    _MODELS.validate_python(dict(models))
    _HASHES.validate_python(dict(config_hashes))


def corpus_fingerprint(offer_ids: Sequence[str]) -> str:
    """The short hash of the sorted offer ids: which corpus a run scored."""
    return short_hash("|".join(sorted(offer_ids)))


def weighting_hash() -> str:
    """The short hash of :data:`WEIGHTS`: a change to the weighting makes results stale."""
    return short_hash(json.dumps(dict(WEIGHTS), sort_keys=True, separators=(",", ":")))


class CriterionScores(BaseModel):
    """The four numeric criteria of one arm, each 0 to 100, on one offer or as means.

    Attributes:
        keyword_recall: The Judge's keyword recall.
        section_header_regularity: The CV structure's regularity, computed.
        narrative_coherence: The Judge's narrative coherence.
        tone_alignment: The Judge's tone alignment.
    """

    model_config = _MODEL

    keyword_recall: Score
    section_header_regularity: Score
    narrative_coherence: Score
    tone_alignment: Score

    @property
    def aggregate(self) -> float:
        """The :data:`WEIGHTS`-weighted mean of the four criteria."""
        values: dict[str, float] = self.model_dump()
        total = sum(WEIGHTS.values())
        return sum(values[name] * weight for name, weight in WEIGHTS.items()) / total


ZERO: Final = CriterionScores(
    keyword_recall=0, section_header_regularity=0, narrative_coherence=0, tone_alignment=0
)
"""What an output that failed a blocking gate (claims or language) scores."""


def criterion_scores(line: JudgeScoreline, cv: CvDocument, *, usable: bool) -> CriterionScores:
    """One arm's scores on one offer: the Judge's three, the computed regularity; 0 if unusable.

    Args:
        line: The Judge's scoreline of the arm's output.
        cv: The arm's output.
        usable: Whether the output passed the blocking gates (claims and language).
    """
    if not usable:
        return ZERO
    return CriterionScores(
        keyword_recall=line.keyword_recall,
        section_header_regularity=section_header_regularity(cv),
        narrative_coherence=line.narrative_coherence,
        tone_alignment=line.tone_alignment,
    )


class OfferOutcome(BaseModel):
    """Both arms on one corpus offer, known by its hash only.

    Attributes:
        offer_id: The short hash of the offer's file content: never its text.
        baseline: The baseline's scores; ``None`` when the Judge could not score it.
        ensemble: The Ensemble's scores; ``None`` when the Judge could not score it.
        baseline_ms: How long the baseline adaptation took, in milliseconds.
        ensemble_ms: How long generation took with the Ensemble on: the baseline, then the
            Ensemble run, in milliseconds.
        ensemble_fallback: Whether the Ensemble had no winner, so its arm is the baseline's
            output, as generation would ship it.
        ensemble_error: Whether the Ensemble run raised (counted apart from the fallbacks; its
            arm is then the baseline's output too).
        baseline_error: Whether the baseline raised something other than a model failure.
    """

    model_config = _MODEL

    offer_id: Hash
    baseline: CriterionScores | None
    ensemble: CriterionScores | None
    baseline_ms: int = Field(ge=0)
    ensemble_ms: int = Field(ge=0)
    ensemble_fallback: bool = False
    ensemble_error: bool = False
    baseline_error: bool = False

    @property
    def scored(self) -> bool:
        """Whether both arms were scored, so the offer counts in the comparison."""
        return self.baseline is not None and self.ensemble is not None


class OfferResult(BaseModel):
    """One offer's line in the results file: its hash, both aggregates and both latencies.

    Attributes:
        offer_id: The short hash of the offer's file content.
        baseline_aggregate: The baseline's aggregate; ``None`` when unscored.
        ensemble_aggregate: The Ensemble's aggregate; ``None`` when unscored.
        baseline_ms: The baseline's duration, in milliseconds.
        ensemble_ms: Generation's duration with the Ensemble on, in milliseconds.
        ensemble_fallback: Whether the Ensemble fell back to the baseline.
    """

    model_config = _MODEL

    offer_id: Hash
    baseline_aggregate: Score | None
    ensemble_aggregate: Score | None
    baseline_ms: int = Field(ge=0)
    ensemble_ms: int = Field(ge=0)
    ensemble_fallback: bool


class ArmSummary(BaseModel):
    """One arm over the scored offers.

    Attributes:
        criteria: Each criterion's mean.
        aggregate: The mean over offers of each offer's aggregate.
        latency_median_ms: The median duration, in milliseconds, over every offer run.
        latency_p95_ms: The 95th percentile (nearest rank), in milliseconds.
    """

    model_config = _MODEL

    criteria: CriterionScores
    aggregate: Score
    latency_median_ms: int = Field(ge=0)
    latency_p95_ms: int = Field(ge=0)


class EvalResults(BaseModel):
    """The results file: aggregates, latencies, hashes and model names; never any text.

    Attributes:
        harness_version: :data:`HARNESS_VERSION` when it was written.
        recorded_at: When the run ended, timezone-aware.
        platform: ``macos``, ``windows`` or ``linux``: which latency target applies.
        models: Each role's ``provider[/endpoint]:model``.
        config_hashes: The hash of each Ensemble prompt file, of the ``models.toml`` rows and
            of the weighting, as they were for this run.
        corpus_size: How many offers the corpus held.
        scored_offers: How many offers both arms were scored on.
        offers: One line per offer, by hash.
        baseline: The baseline arm.
        ensemble: The Ensemble arm.
        ensemble_win_rate: The share of scored offers where the Ensemble's aggregate is
            strictly higher than the baseline's, 0 to 1.
        ensemble_fallbacks: How many runs had no winner and shipped the baseline.
        ensemble_errors: How many Ensemble runs raised (and shipped the baseline).
        baseline_errors: How many baseline runs raised something other than a model failure.
        baseline_unscored: How many offers have no baseline score.
        ensemble_unscored: How many offers have no Ensemble score.
        slow_path_count: How many model calls were tagged ``slow_path`` (over 60 s).
        fallback_used_count: How many model calls were answered by a fallback row.
        corpus_fingerprint: :func:`corpus_fingerprint` of the offers' ids.
        cv_version: The CV input version both arms adapted.
        scorer_is_judge: Always true: the scoring Judge is the model that picked the Ensemble's
            winner, a bias in the Ensemble's favour.
    """

    model_config = _MODEL

    harness_version: int = Field(ge=1)
    recorded_at: AwareDatetime
    platform: Platform
    models: dict[RoleName, ModelName]
    config_hashes: dict[TrackedName, Hash]
    corpus_size: int = Field(ge=MIN_CORPUS_SIZE)
    scored_offers: int = Field(ge=MIN_CORPUS_SIZE)
    offers: tuple[OfferResult, ...]
    baseline: ArmSummary
    ensemble: ArmSummary
    ensemble_win_rate: float = Field(ge=0, le=1, allow_inf_nan=False)
    ensemble_fallbacks: int = Field(ge=0)
    ensemble_errors: int = Field(ge=0)
    baseline_errors: int = Field(ge=0)
    baseline_unscored: int = Field(ge=0)
    ensemble_unscored: int = Field(ge=0)
    slow_path_count: int = Field(ge=0)
    fallback_used_count: int = Field(ge=0)
    corpus_fingerprint: Hash
    cv_version: int = Field(ge=1)
    scorer_is_judge: Literal[True] = True

    @model_validator(mode="after")
    def _counts_agree(self) -> Self:
        if self.corpus_size != len(self.offers):
            raise ValueError("corpus_size must equal the number of offers")
        if self.scored_offers > self.corpus_size:
            raise ValueError("scored_offers cannot exceed corpus_size")
        return self


class NothingScoredError(ValueError):
    """No offer was scored on both arms, so there is nothing to compare."""


def median_ms(values: Sequence[int]) -> int:
    """The median of ``values``, rounded to the millisecond.

    Raises:
        ValueError: ``values`` is empty.
    """
    if not values:
        raise ValueError("no duration to summarise")
    return round(statistics.median(values))


def p95_ms(values: Sequence[int]) -> int:
    """The 95th percentile of ``values`` by nearest rank.

    Raises:
        ValueError: ``values`` is empty.
    """
    if not values:
        raise ValueError("no duration to summarise")
    ordered = sorted(values)
    return ordered[math.ceil(0.95 * len(ordered)) - 1]


def _mean_scores(scores: Sequence[CriterionScores]) -> CriterionScores:
    dumped = [item.model_dump() for item in scores]
    means = {name: statistics.fmean(item[name] for item in dumped) for name in CRITERIA}
    return CriterionScores.model_validate(means)


def _arm(scores: Sequence[CriterionScores], durations: Sequence[int]) -> ArmSummary:
    return ArmSummary(
        criteria=_mean_scores(scores),
        aggregate=statistics.fmean(item.aggregate for item in scores),
        latency_median_ms=median_ms(durations),
        latency_p95_ms=p95_ms(durations),
    )


def _line(outcome: OfferOutcome) -> OfferResult:
    return OfferResult(
        offer_id=outcome.offer_id,
        baseline_aggregate=None if outcome.baseline is None else outcome.baseline.aggregate,
        ensemble_aggregate=None if outcome.ensemble is None else outcome.ensemble.aggregate,
        baseline_ms=outcome.baseline_ms,
        ensemble_ms=outcome.ensemble_ms,
        ensemble_fallback=outcome.ensemble_fallback,
    )


def summarise(
    outcomes: Sequence[OfferOutcome],
    *,
    recorded_at: datetime,
    platform: Platform,
    models: Mapping[str, str],
    config_hashes: Mapping[str, str],
    slow_path_count: int,
    fallback_used_count: int,
    cv_version: int,
) -> EvalResults:
    """The results file of a run: both arms over the offers scored on both.

    The latencies cover every offer run, scored or not: a slow run the Judge could not score
    still took its time.

    Raises:
        NothingScoredError: No offer was scored on both arms.
        ValidationError: A field is out of its bounds (fewer than :data:`MIN_CORPUS_SIZE`
            offers scored on both arms, say).
    """
    scored = [item for item in outcomes if item.scored]
    if not scored:
        raise NothingScoredError("the Judge scored no offer on both arms: nothing to compare")
    baseline = [item.baseline for item in scored if item.baseline is not None]
    ensemble = [item.ensemble for item in scored if item.ensemble is not None]
    wins = sum(
        1
        for item in scored
        if item.baseline is not None
        and item.ensemble is not None
        and item.ensemble.aggregate > item.baseline.aggregate
    )
    return EvalResults(
        harness_version=HARNESS_VERSION,
        recorded_at=recorded_at,
        platform=platform,
        models=dict(models),
        config_hashes=dict(config_hashes),
        corpus_size=len(outcomes),
        scored_offers=len(scored),
        offers=tuple(_line(item) for item in outcomes),
        baseline=_arm(baseline, [item.baseline_ms for item in outcomes]),
        ensemble=_arm(ensemble, [item.ensemble_ms for item in outcomes]),
        ensemble_win_rate=wins / len(scored),
        ensemble_fallbacks=sum(1 for item in outcomes if item.ensemble_fallback),
        ensemble_errors=sum(1 for item in outcomes if item.ensemble_error),
        baseline_errors=sum(1 for item in outcomes if item.baseline_error),
        baseline_unscored=sum(1 for item in outcomes if item.baseline is None),
        ensemble_unscored=sum(1 for item in outcomes if item.ensemble is None),
        slow_path_count=slow_path_count,
        fallback_used_count=fallback_used_count,
        corpus_fingerprint=corpus_fingerprint([item.offer_id for item in outcomes]),
        cv_version=cv_version,
    )


class GateFailure(BaseModel):
    """One broken gate rule: its name and what to do.

    Attributes:
        rule: The rule's name, such as ``aggregate_floor``.
        message: Why it failed, with numbers and file names only.
    """

    model_config = _MODEL

    rule: str
    message: str


def _seconds(ms: int) -> str:
    return f"{ms / 1000:g} s"


def _aggregate_failure(baseline: EvalResults, latest: EvalResults) -> GateFailure | None:
    floor = AGGREGATE_FLOOR * baseline.ensemble.aggregate
    if latest.ensemble.aggregate >= floor:
        return None
    return GateFailure(
        rule=RULE_AGGREGATE,
        message=(
            f"the Ensemble aggregate {latest.ensemble.aggregate:.1f} is below "
            f"{AGGREGATE_FLOOR * 100:g} % of the baseline file's "
            f"{baseline.ensemble.aggregate:.1f} (floor {floor:.1f})"
        ),
    )


def _latency_failures(latest: EvalResults) -> list[GateFailure]:
    target = LATENCY_TARGETS_MS.get(latest.platform)
    arm = latest.ensemble
    if target is None:
        return [
            GateFailure(
                rule=RULE_LATENCY_MEDIAN,
                message=(
                    f"no latency target for platform {latest.platform}: record the evaluation "
                    "on macOS or Windows"
                ),
            )
        ]
    failures: list[GateFailure] = []
    if arm.latency_median_ms > target:
        failures.append(
            GateFailure(
                rule=RULE_LATENCY_MEDIAN,
                message=(
                    f"the Ensemble median {_seconds(arm.latency_median_ms)} is over the "
                    f"{latest.platform} latency target of {_seconds(target)}"
                ),
            )
        )
    p95_cap = round(P95_FACTOR * arm.latency_median_ms)
    if arm.latency_p95_ms > p95_cap:
        failures.append(
            GateFailure(
                rule=RULE_LATENCY_P95,
                message=(
                    f"the Ensemble P95 {_seconds(arm.latency_p95_ms)} is over the latency "
                    f"target of {P95_FACTOR:g} x its median ({_seconds(p95_cap)})"
                ),
            )
        )
    return failures


def _stale_failure(latest: EvalResults, current: Mapping[str, str]) -> GateFailure | None:
    recorded = latest.config_hashes
    changed = sorted(
        name for name in set(recorded) | set(current) if recorded.get(name) != current.get(name)
    )
    if not changed:
        return None
    return GateFailure(
        rule=RULE_STALE,
        message=(
            f"{', '.join(changed)} changed since the results were recorded: re-run the "
            "evaluation (uv run python scripts/eval_ensemble.py)"
        ),
    )


def _comparison_failures(baseline: EvalResults, latest: EvalResults) -> list[GateFailure]:
    """The rules comparing ``latest`` with ``baseline``: same harness, same corpus, the floor."""
    failures: list[GateFailure] = []
    if baseline.harness_version != latest.harness_version:
        failures.append(
            GateFailure(
                rule=RULE_HARNESS,
                message=(
                    f"the baseline was recorded by harness v{baseline.harness_version} and "
                    f"the latest by v{latest.harness_version}: accept a new baseline"
                ),
            )
        )
    if baseline.corpus_fingerprint != latest.corpus_fingerprint:
        failures.append(
            GateFailure(
                rule=RULE_CORPUS,
                message=(
                    "the baseline and the latest results scored different corpora: re-run on "
                    "the baseline's corpus, or accept a new baseline"
                ),
            )
        )
    if failures:  # not comparable: the floor would compare different things
        return failures
    aggregate = _aggregate_failure(baseline, latest)
    return [] if aggregate is None else [aggregate]


def gate_failures(
    baseline: EvalResults | None, latest: EvalResults, current_hashes: Mapping[str, str]
) -> tuple[GateFailure, ...]:
    """Every gate rule ``latest`` breaks; empty when it passes.

    Args:
        baseline: The accepted reference; ``None`` before one is accepted, when only the
            latency and freshness rules apply.
        latest: The most recent run.
        current_hashes: The hashes of the tracked files as they are now.
    """
    failures: list[GateFailure] = []
    if latest.harness_version != HARNESS_VERSION:
        failures.append(
            GateFailure(
                rule=RULE_HARNESS,
                message=(
                    f"the latest results were recorded by harness v{latest.harness_version}, "
                    f"this is v{HARNESS_VERSION}: re-run the evaluation"
                ),
            )
        )
    if baseline is not None:
        failures += _comparison_failures(baseline, latest)
    failures += _latency_failures(latest)
    stale = _stale_failure(latest, current_hashes)
    if stale is not None:
        failures.append(stale)
    return tuple(failures)


def honesty_warning(latest: EvalResults) -> str | None:
    """A warning when the Ensemble does not beat the baseline in ``latest``, else ``None``.

    It never fails the gate: a negative result is a result, written up as such.
    """
    if latest.ensemble.aggregate > latest.baseline.aggregate:
        return None
    return (
        f"the Ensemble aggregate {latest.ensemble.aggregate:.1f} does not beat the baseline's "
        f"{latest.baseline.aggregate:.1f}: keep PROPULSE_ENSEMBLE off and amend ADR-0001 "
        "(eval/README.md, the honesty rule)"
    )
