"""Stories 4.1 and 4.2: the Ensemble's adapters, candidates, gates and runs, defined once."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from propulse.domain.adaptation import GatedAttempt
from propulse.domain.claim_diff import ClaimDiff, Finding
from propulse.domain.claims import Claim, ClaimKind
from propulse.domain.cv import CvDocument, CvHeader
from propulse.domain.ensemble import (
    MAX_REASON_LENGTH,
    CvCandidate,
    DiscardedCandidate,
    DiscardGate,
    DroppedNode,
    EnsembleAdapter,
    EnsembleRun,
    GatedCandidate,
    GateFailure,
    RunStatus,
    ensemble_run_key,
    gate_failures,
    section_headings,
)
from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole
from propulse.domain.run_keys import stage_run_key
from propulse.domain.tone import ToneRule, ToneVerdict, ToneViolation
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


# --------------------------------------------------------------------------- story 4.2


def _candidate(adapter: EnsembleAdapter) -> CvCandidate:
    return CvCandidate(adapter=adapter, role=adapter.role, cv=adapted_document(), duration_ms=1)


def _survivor(adapter: EnsembleAdapter) -> GatedCandidate:
    return GatedCandidate(adapter=adapter, role=adapter.role, cv=adapted_document(), duration_ms=1)


def _discarded(adapter: EnsembleAdapter, *failures: GateFailure) -> DiscardedCandidate:
    return DiscardedCandidate(adapter=adapter, failures=failures)


TONE = GateFailure(gate=DiscardGate.TONE, codes=("em_dash",))
CLAIMS = GateFailure(gate=DiscardGate.CLAIMS, codes=("dropped:abc",))


def test_every_candidate_must_be_gated_once() -> None:
    ats = _candidate(EnsembleAdapter.ATS)

    with pytest.raises(ValidationError, match="gated once"):
        EnsembleRun(candidates=(ats,))
    with pytest.raises(ValidationError, match="gated once"):
        EnsembleRun(
            candidates=(ats,),
            survivors=(_survivor(EnsembleAdapter.ATS),),
            discarded=(_discarded(EnsembleAdapter.ATS, TONE),),
        )
    with pytest.raises(ValidationError, match="gated once"):
        EnsembleRun(survivors=(_survivor(EnsembleAdapter.ATS),))


def test_a_discard_names_at_least_one_failure() -> None:
    with pytest.raises(ValidationError):
        DiscardedCandidate(adapter=EnsembleAdapter.ATS, failures=())


def test_status_and_reason_follow_the_survivors() -> None:
    ats, recruiter, balanced = EnsembleAdapter
    two = EnsembleRun(
        candidates=(_candidate(ats), _candidate(recruiter)),
        dropped=(DroppedNode(adapter=balanced, reason="timeout"),),
        survivors=(_survivor(ats), _survivor(recruiter)),
    )
    one = EnsembleRun(
        candidates=(_candidate(ats), _candidate(recruiter)),
        dropped=(DroppedNode(adapter=balanced, reason="timeout"),),
        survivors=(_survivor(ats),),
        discarded=(_discarded(recruiter, CLAIMS, TONE),),
    )
    errored = GateFailure(gate=DiscardGate.ERROR, codes=("LlmUnavailable",))

    assert (two.status, two.reason) == (RunStatus.OK, None)
    assert one.status is RunStatus.DEGRADED
    assert one.reason == "recruiter discarded by claims and tone; balanced dropped: timeout"
    assert EnsembleRun().status is RunStatus.NO_SURVIVOR
    assert EnsembleRun().reason == "no adapter ran"
    assert errored.label == "error: LlmUnavailable"
    assert GateFailure(gate=DiscardGate.TIMEOUT).label == "timeout"
    assert _discarded(ats, CLAIMS, CLAIMS, TONE).gates == ("claims", "tone")
    assert _discarded(ats, TONE).role is LlmRole.ENSEMBLE_ATS


def _gated(**changes: object) -> GatedAttempt:
    base = GatedAttempt(
        output=adapted_document(), verdict=ClaimDiff(passed=True), tone=ToneVerdict()
    )
    return base.model_copy(update=changes)


def test_gate_failures_name_the_blocking_gates_and_their_codes_never_text() -> None:
    finding = Finding(kind=ClaimKind.BULLET, text="PROPULSE-SECRET invented", reason="no_source")
    dropped = Claim(fingerprint="f" * 16, kind=ClaimKind.BULLET, text="PROPULSE-SECRET kept")
    tone = ToneVerdict(
        violations=(
            ToneViolation(rule=ToneRule.BANNED_PHRASE, phrase="synergy"),
            ToneViolation(rule=ToneRule.SENTENCE_LENGTH, phrase="31.0"),
            ToneViolation(rule=ToneRule.EM_DASH, phrase="PROPULSE-SECRET a bullet"),
            ToneViolation(rule=ToneRule.EM_DASH, phrase="PROPULSE-SECRET another"),
        )
    )
    gated = _gated(
        verdict=ClaimDiff(fabrications=(finding,), drops=(dropped,), passed=False),
        detected="fr",
        tone=tone,
        missing=("RAG",),
    )

    failures = gate_failures(gated)

    assert [f.gate for f in failures] == [
        DiscardGate.CLAIMS,
        DiscardGate.LANGUAGE,
        DiscardGate.TONE,
    ]
    assert failures[0].codes == (
        f"fabricated:no_source:{short_hash(finding.text)}",
        f"dropped:{'f' * 16}",
    )
    assert failures[1].codes == ("detected:fr",)
    assert failures[2].codes == ("banned_phrase:synergy", "sentence_length:31.0", "em_dash")
    assert "PROPULSE-SECRET" not in repr(failures)


def test_a_missing_keyword_is_no_gate_failure() -> None:
    assert gate_failures(_gated(missing=("RAG",))) == ()


@pytest.mark.parametrize("claims_pass", [True, False])
@pytest.mark.parametrize("detected", [None, "fr"])
@pytest.mark.parametrize("tone_pass", [True, False])
@pytest.mark.parametrize("missing", [(), ("RAG",)])
def test_a_candidate_survives_exactly_when_the_baseline_would_find_it_usable_and_tone_clean(
    claims_pass: bool, detected: str | None, tone_pass: bool, missing: tuple[str, ...]
) -> None:
    drop = Claim(fingerprint="d" * 16, kind=ClaimKind.BULLET, text="kept")
    verdict = ClaimDiff(passed=True) if claims_pass else ClaimDiff(drops=(drop,), passed=False)
    violation = ToneViolation(rule=ToneRule.BANNED_PHRASE, phrase="synergy")
    tone = ToneVerdict() if tone_pass else ToneVerdict(violations=(violation,))
    gated = _gated(verdict=verdict, detected=detected, tone=tone, missing=missing)

    assert (not gate_failures(gated)) == (gated.usable and gated.tone.passed)
