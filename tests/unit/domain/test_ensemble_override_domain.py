"""Story 4.5 in the domain: who may be chosen, the adopted run key, and the overridden marker."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.adaptation import NewAdaptation
from propulse.domain.brief import BriefCv
from propulse.domain.cv_structure import section_regularity
from propulse.domain.ensemble import DiscardGate, EnsembleAdapter, GateFailure, RunStatus
from propulse.domain.ensemble_override import (
    NewEnsembleOverride,
    override_run_key,
    selectable,
)
from propulse.domain.ensemble_record import CandidateOutcome, CandidateRecord, NewEnsembleRecord
from tests.fixtures.adaptation import adapted_document

ATS, RECRUITER, BALANCED = EnsembleAdapter
RUN_ID = UUID("01a1014b-0000-7000-8000-0000000000cc")


def _record() -> NewEnsembleRecord:
    kept = CandidateRecord(
        adapter=RECRUITER,
        outcome=CandidateOutcome.KEPT,
        cv=adapted_document(),
        section_header_regularity=80,
        factual_preservation="enforced",
    )
    gone = CandidateRecord(
        adapter=ATS,
        outcome=CandidateOutcome.DISCARDED,
        failures=(GateFailure(gate=DiscardGate.TONE, codes=("em_dash",)),),
    )
    lost = CandidateRecord(adapter=BALANCED, outcome=CandidateOutcome.DROPPED, drop_reason="x")
    return NewEnsembleRecord(
        offer_id=RUN_ID,
        run_key="a" * 16,
        config_version="b" * 16,
        status=RunStatus.DEGRADED,
        reason="ats discarded by tone; balanced dropped: x",
        winner=RECRUITER,
        rationale="The only survivor.",
        candidates=(gone, kept, lost),
    )


def test_only_kept_candidates_are_selectable() -> None:
    assert selectable(_record()) == (RECRUITER,)


def test_each_override_is_adopted_under_a_key_of_its_own() -> None:
    first = override_run_key("a" * 16, RUN_ID, UUID(int=1))
    second = override_run_key("a" * 16, RUN_ID, UUID(int=2))

    assert first != second
    assert len(first) == 16 and int(first, 16) >= 0


@pytest.mark.parametrize(
    ("origin", "to", "overrules", "unjudged"),
    [(ATS, RECRUITER, True, False), (ATS, ATS, False, False), (None, BALANCED, False, True)],
)
def test_an_override_overrules_only_a_judges_winner_it_differs_from(
    origin: EnsembleAdapter | None, to: EnsembleAdapter, overrules: bool, unjudged: bool
) -> None:
    override = NewEnsembleOverride(
        application_id=RUN_ID,
        offer_id=RUN_ID,
        ensemble_run_id=RUN_ID,
        from_adapter=origin,
        to_adapter=to,
        adaptation_run_key="c" * 16,
    )

    assert override.overrules is overrules
    assert override.unjudged is unjudged


def test_only_an_ensemble_candidate_can_be_marked_overridden() -> None:
    fields = {
        "run_key": "c" * 16,
        "cache_key": "c" * 16,
        "offer_id": RUN_ID,
        "cv_document": adapted_document(),
        "target_language": "en",
        "cv_version": 1,
        "prompt_version": "p",
    }
    with pytest.raises(ValidationError, match="chosen over the Judge's pick"):
        NewAdaptation.model_validate({**fields, "ensemble_overridden": True})

    chosen = NewAdaptation.model_validate(
        {
            **fields,
            "source": "ensemble",
            "ensemble_run_id": RUN_ID,
            "ensemble_winner": "ats",
            "ensemble_overridden": True,
        }
    )
    assert chosen.adopted and chosen.ensemble_overridden and chosen.chosen
    with pytest.raises(ValidationError, match="overrules no pick"):
        NewAdaptation.model_validate(
            {
                **fields,
                "source": "ensemble",
                "ensemble_run_id": RUN_ID,
                "ensemble_winner": "ats",
                "ensemble_overridden": True,
                "ensemble_unjudged": True,
            }
        )
    with pytest.raises(ValidationError, match="chosen over the Judge's pick"):
        NewAdaptation.model_validate({**fields, "ensemble_unjudged": True})


def test_the_briefs_cv_is_overridden_only_for_an_ensemble_source() -> None:
    fields = {
        "cv_document": adapted_document(),
        "target_language": "en",
        "created_at": "2026-10-03T08:00:00.000Z",
        "section_regularity": section_regularity(adapted_document()),
        "package_url": "http://127.0.0.1:8000/offers/3/package",
    }
    with pytest.raises(ValidationError, match="chosen over the Judge's pick"):
        BriefCv.model_validate({**fields, "overridden": True})

    chosen = BriefCv.model_validate({**fields, "source": "ensemble", "overridden": True})
    assert chosen.overridden
    with pytest.raises(ValidationError, match="chosen over the Judge's pick"):
        BriefCv.model_validate({**fields, "unjudged": True})
    with pytest.raises(ValidationError, match="overrules no pick"):
        BriefCv.model_validate(
            {**fields, "source": "ensemble", "overridden": True, "unjudged": True}
        )
