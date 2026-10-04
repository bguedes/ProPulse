"""Story 4.3b: an adaptation's source, an adopted winner's run key, a fallback's reason."""

from typing import get_args
from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.adaptation import EnsembleWinner, NewAdaptation
from propulse.domain.ensemble import EnsembleAdapter, RunStatus
from propulse.domain.ensemble_adoption import (
    MAX_FALLBACK_REASON_LENGTH,
    NewEnsembleFallback,
    adopted_run_key,
    clip_reason,
    fallback_reason,
)
from propulse.domain.ensemble_record import CandidateOutcome, CandidateRecord, NewEnsembleRecord
from propulse.domain.ids import uuid7
from tests.fixtures.adaptation import adapted_document

KEY = "a" * 16
RUN_ID = UUID("01999999-0000-7000-8000-000000000001")


def adaptation(**changes: object) -> NewAdaptation:
    fields: dict[str, object] = {
        "run_key": KEY,
        "cache_key": KEY,
        "offer_id": uuid7(),
        "cv_document": adapted_document(),
        "target_language": "en",
        "cv_version": 1,
        "prompt_version": "p",
    }
    return NewAdaptation.model_validate({**fields, **changes})


def test_an_adaptation_is_the_baselines_by_default() -> None:
    plain = adaptation()

    assert plain.source == "baseline" and not plain.adopted
    assert plain.ensemble_run_id is None and plain.ensemble_winner is None


def test_an_ensemble_winner_names_its_run_and_its_adapter() -> None:
    won = adaptation(source="ensemble", ensemble_run_id=RUN_ID, ensemble_winner="recruiter")

    assert won.adopted and won.ensemble_winner == "recruiter"


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "ensemble"},
        {"source": "ensemble", "ensemble_run_id": RUN_ID},
        {"source": "ensemble", "ensemble_winner": "ats"},
        {"ensemble_run_id": RUN_ID},
        {"ensemble_winner": "ats"},
        {"source": "judge"},
        {"source": "ensemble", "ensemble_run_id": RUN_ID, "ensemble_winner": "judge"},
    ],
)
def test_a_source_that_does_not_fit_its_run_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        adaptation(**changes)


def test_the_winner_names_are_the_adapters() -> None:
    assert set(get_args(EnsembleWinner.__value__)) == {adapter.value for adapter in EnsembleAdapter}


def test_an_adopted_run_key_follows_the_stored_run() -> None:
    first = adopted_run_key(KEY, RUN_ID)

    assert first == adopted_run_key(KEY, RUN_ID)
    assert first != adopted_run_key(KEY, uuid7())
    assert first != adopted_run_key("b" * 16, RUN_ID)
    assert len(first) == 16 and int(first, 16) >= 0


def _kept(adapter: EnsembleAdapter) -> CandidateRecord:
    return CandidateRecord(
        adapter=adapter,
        outcome=CandidateOutcome.KEPT,
        cv=adapted_document(),
        section_header_regularity=86,
        factual_preservation="enforced",
    )


def _record(status: RunStatus, **changes: object) -> NewEnsembleRecord:
    fields: dict[str, object] = {
        "offer_id": uuid7(),
        "run_key": KEY,
        "config_version": "c" * 16,
        "status": status,
    }
    return NewEnsembleRecord.model_validate({**fields, **changes})


def test_a_run_with_a_winner_has_no_fallback() -> None:
    won = _record(
        RunStatus.DEGRADED,
        reason="ats dropped: timeout",
        winner="recruiter",
        rationale="The only survivor.",
        candidates=(_kept(EnsembleAdapter.RECRUITER),),
    )

    assert fallback_reason(won) is None


def test_no_survivor_names_the_runs_reason() -> None:
    none = _record(RunStatus.NO_SURVIVOR, reason="ats discarded by claims")

    assert fallback_reason(none) == "no candidate survived: ats discarded by claims"


def test_an_unavailable_judge_is_named() -> None:
    unavailable = _record(
        RunStatus.JUDGE_UNAVAILABLE,
        reason="judge unavailable: timeout",
        judge_failure="timeout",
        candidates=(_kept(EnsembleAdapter.ATS),),
    )

    assert fallback_reason(unavailable) == "the Judge was unavailable: timeout"


def test_a_reason_is_kept_on_one_line_within_its_length() -> None:
    assert clip_reason("a\nb c   d") == "a b c d"
    assert len(clip_reason("x" * 2000)) == MAX_FALLBACK_REASON_LENGTH
    assert clip_reason("  ") == "no reason given"


def test_a_fallback_is_one_line() -> None:
    with pytest.raises(ValidationError):
        NewEnsembleFallback(offer_id=uuid7(), adaptation_run_key=KEY, reason="a\nb")
    with pytest.raises(ValidationError):
        NewEnsembleFallback(offer_id=uuid7(), adaptation_run_key="nope", reason="a")
