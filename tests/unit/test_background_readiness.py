"""What each background job waits for (epic-2 retro A4), read from a hand-built gate report."""

from collections.abc import Callable
from pathlib import Path

import pytest

from propulse.api import app as app_module
from propulse.composition import generator_ready, scorer_ready, watcher_ready
from propulse.config.models import ModelConfig, ModelRow
from propulse.config.settings import Settings
from propulse.domain.llm import Provider
from propulse.domain.preconditions import (
    ORDER,
    CheckOutcome,
    CheckResult,
    GateReport,
    Precondition,
    blocked,
)

PASS, FAIL = CheckOutcome.PASS, CheckOutcome.FAIL
LOCAL_ROW = ModelRow(
    name="SCORER",
    provider=Provider.LMSTUDIO,
    model="m",
    timeout_s=60,
    max_retries=1,
    temperature=0.0,
    seed=42,
)
HOSTED_ROW = ModelRow(
    name="SCORER",
    provider=Provider.ANTHROPIC,
    model="claude-x",
    effort="low",
    timeout_s=60,
    max_retries=1,
)


def _routing(primary: ModelRow, fallback: ModelRow | None = None) -> ModelConfig:
    if fallback is None:
        return ModelConfig(rows={"SCORER": primary})
    renamed = fallback.model_copy(update={"name": "SCORER_FALLBACK"})
    head = primary.model_copy(update={"fallback": "SCORER_FALLBACK"})
    return ModelConfig(rows={"SCORER": head, "SCORER_FALLBACK": renamed})


def _report(*outcomes: CheckOutcome) -> GateReport:
    """A report as ``evaluate`` builds it: after the first failure, the rest are blocked."""
    results: list[CheckResult] = []
    failed: Precondition | None = None
    for precondition, outcome in zip(ORDER, outcomes, strict=True):
        if failed is not None:
            results.append(blocked(precondition, failed))
            continue
        remedy = "fix it" if outcome is FAIL else None
        results.append(
            CheckResult(precondition=precondition, outcome=outcome, resolved="x", remedy=remedy)
        )
        if outcome is FAIL:
            failed = precondition
    return GateReport(results=tuple(results))


class CvVersions:
    """Counts the CV-version reads: the Scorer's own CV check reads it when no file is there."""

    def __init__(self, version: int | None) -> None:
        self.version = version
        self.reads = 0

    def __call__(self) -> int | None:
        self.reads += 1
        return self.version


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    """Settings whose CV file does not exist."""
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PROPULSE_CV_SOURCE", str(tmp_path / "inbox" / "cv.docx"))
    return Settings()


def _gate(*outcomes: CheckOutcome) -> Callable[[], GateReport]:
    report = _report(*outcomes)
    return lambda: report


@pytest.mark.parametrize(
    ("outcomes", "ready"),
    [
        ((PASS, PASS, PASS), True),
        ((PASS, FAIL, PASS), True),  # a down local server
        ((PASS, PASS, FAIL), True),  # a missing CV
        ((FAIL, PASS, PASS), False),  # the keychain alone decides
    ],
)
def test_the_watcher_waits_for_the_keychain_alone(
    outcomes: tuple[CheckOutcome, ...], ready: bool
) -> None:
    assert watcher_ready(_gate(*outcomes))() is ready


@pytest.mark.parametrize(
    ("outcomes", "ready"),
    [
        ((PASS, PASS, PASS), True),
        ((FAIL, PASS, PASS), False),
        ((PASS, FAIL, PASS), False),
        ((PASS, PASS, FAIL), False),
    ],
)
def test_the_generator_waits_for_every_check(
    outcomes: tuple[CheckOutcome, ...], ready: bool
) -> None:
    assert generator_ready(_gate(*outcomes))() is ready


@pytest.mark.parametrize("fallback", [None, HOSTED_ROW])
def test_a_local_primary_waits_for_the_whole_gate_even_with_a_hosted_fallback(
    settings: Settings, fallback: ModelRow | None
) -> None:
    cv = CvVersions(1)
    routing = _routing(LOCAL_ROW, fallback)

    assert (
        scorer_ready(_gate(PASS, FAIL, PASS), settings, routing=routing, cv_version=cv)() is False
    )
    assert (
        scorer_ready(_gate(PASS, PASS, FAIL), settings, routing=routing, cv_version=cv)() is False
    )
    assert scorer_ready(_gate(PASS, PASS, PASS), settings, routing=routing, cv_version=cv)() is True
    assert cv.reads == 0  # the shared gate decides


@pytest.mark.parametrize("fallback", [None, LOCAL_ROW])
def test_a_hosted_primary_runs_while_local_inference_fails(
    settings: Settings, fallback: ModelRow | None
) -> None:
    cv = CvVersions(3)  # imported into the store, no file in the inbox

    ready = scorer_ready(
        _gate(PASS, FAIL, PASS), settings, routing=_routing(HOSTED_ROW, fallback), cv_version=cv
    )

    assert ready() is True
    assert cv.reads == 1


def test_a_hosted_primary_still_waits_for_the_cv(settings: Settings) -> None:
    ready = scorer_ready(
        _gate(PASS, FAIL, PASS), settings, routing=_routing(HOSTED_ROW), cv_version=CvVersions(None)
    )

    assert ready() is False


def test_a_hosted_primary_waits_for_the_keychain(settings: Settings) -> None:
    cv = CvVersions(1)
    ready = scorer_ready(
        _gate(FAIL, PASS, PASS), settings, routing=_routing(HOSTED_ROW), cv_version=cv
    )

    assert ready() is False
    assert cv.reads == 0


def test_a_hosted_primary_reads_the_shared_cv_result_while_local_inference_passes(
    settings: Settings,
) -> None:
    cv = CvVersions(1)
    routing = _routing(HOSTED_ROW)

    assert (
        scorer_ready(_gate(PASS, PASS, FAIL), settings, routing=routing, cv_version=cv)() is False
    )
    assert scorer_ready(_gate(PASS, PASS, PASS), settings, routing=routing, cv_version=cv)() is True
    assert cv.reads == 0  # never checked twice: the shared cache already ran it


def test_the_hosted_scorers_own_cv_check_runs_at_most_once_per_ttl(settings: Settings) -> None:
    now = [100.0]
    cv = CvVersions(None)
    ready = scorer_ready(
        _gate(PASS, FAIL, PASS),
        settings,
        routing=_routing(HOSTED_ROW),
        cv_version=cv,
        clock=lambda: now[0],
    )

    assert ready() is False
    cv.version = 1  # imported meanwhile
    now[0] += app_module.GATE_TTL_SECONDS / 2
    assert ready() is False  # still the cached result
    now[0] += app_module.GATE_TTL_SECONDS / 2

    assert ready() is True
    assert cv.reads == 2
