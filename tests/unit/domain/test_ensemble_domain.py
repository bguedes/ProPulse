"""Story 4.1: the Ensemble's adapters, candidates and runs, defined once (AD-19)."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.cv import CvDocument, CvHeader
from propulse.domain.ensemble import (
    MAX_REASON_LENGTH,
    CvCandidate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    ensemble_run_key,
    section_headings,
)
from propulse.domain.llm import LlmRole
from propulse.domain.run_keys import stage_run_key
from tests.fixtures.adaptation import adapted_document

OFFER = UUID(int=7)


def test_each_adapter_answers_as_its_own_role_and_stage() -> None:
    assert [(a.role, a.stage) for a in EnsembleAdapter] == [
        (LlmRole.ENSEMBLE_ATS, "ensemble:ats"),
        (LlmRole.ENSEMBLE_RECRUITER, "ensemble:recruiter"),
        (LlmRole.ENSEMBLE_BALANCED, "ensemble:balanced"),
    ]


def test_the_run_key_is_the_stage_key_of_ensemble_adapter() -> None:
    key = ensemble_run_key(EnsembleAdapter.ATS, OFFER, "a" * 16, "b" * 16)

    assert key == stage_run_key("ensemble:ats", OFFER, "a" * 16, "b" * 16)
    assert key != ensemble_run_key(EnsembleAdapter.RECRUITER, OFFER, "a" * 16, "b" * 16)
    assert len(key) == 16


def test_a_candidate_must_carry_its_adapters_role() -> None:
    with pytest.raises(ValidationError, match="answers as"):
        CvCandidate(
            adapter=EnsembleAdapter.ATS,
            role=LlmRole.ENSEMBLE_BALANCED,
            cv=adapted_document(),
            duration_ms=1,
        )


def test_a_run_holds_each_adapter_once() -> None:
    candidate = CvCandidate(
        adapter=EnsembleAdapter.ATS, role=LlmRole.ENSEMBLE_ATS, cv=adapted_document(), duration_ms=1
    )
    dropped = DroppedNode(adapter=EnsembleAdapter.ATS, reason="timeout")

    with pytest.raises(ValidationError, match="more than once"):
        EnsembleRun(candidates=(candidate,), dropped=(dropped,))
    assert dropped.role is LlmRole.ENSEMBLE_ATS


def test_a_long_reason_is_cut_never_refused() -> None:
    dropped = DroppedNode(adapter=EnsembleAdapter.ATS, reason="E" * (MAX_REASON_LENGTH + 50))

    assert dropped.reason == "E" * MAX_REASON_LENGTH


def test_a_run_is_frozen() -> None:
    run = EnsembleRun()

    with pytest.raises(ValidationError):
        run.candidates = ()  # type: ignore[misc]


def test_section_headings_count_items_and_hold_no_text() -> None:
    cv = adapted_document()

    headings = section_headings(cv)

    assert headings[0] == "header"
    assert f"experience ({len(cv.experience)})" in headings
    assert all(cv.header.name not in heading for heading in headings)
    assert section_headings(CvDocument(header=CvHeader(name="A"))) == ("header",)
