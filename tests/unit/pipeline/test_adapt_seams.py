"""The adaptation stage's seams, the Ensemble's entry points (retro item 15, story 4.1)."""

from collections.abc import Callable, Iterator, Sequence
from uuid import UUID

import pytest
from pydantic import BaseModel

from propulse import observability
from propulse.domain.adaptation import Adaptation, AdaptInputs, GatedAttempt, Rejection
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.claims import ClaimKind, fingerprint
from propulse.domain.cv import CvDocument
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.tone import ToneRule
from propulse.pipeline.stages.adapt_records import KeptClean
from propulse.ports.errors import NoCvImported, OfferNotHydrated, OfferNotScored
from tests.fixtures.adapt_rig import BUDGET, EXTRACTOR_BUDGET, OFFER_TEXT, Rig
from tests.fixtures.adaptation import (
    ADAPTED_MARKER,
    adapted_document,
    items_of,
    pairing,
    score_in,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.cv.persona import faithful_document
from tests.fixtures.ensemble import FRENCH_SUMMARY
from tests.fixtures.scoring import offer

# Recorded on the unsplit stage at ecc7849: the split must not invalidate any cache. Update these
# pins only together with an intentional prompt or gate-version change, never to make a refactor
# pass.
PINNED_PROMPT_VERSION = "bf095cf1334a6947"
PINNED_CONFIG_VERSION = "bfe508bd37c1406b"
PINNED_OFFER_ID = UUID("01a1014b-0000-7000-8000-000000000001")
PINNED_CACHE_KEY = "9f43f541e918be27"
PINNED_FR_OFFER_ID = UUID("01a1014b-0000-7000-8000-000000000002")
PINNED_FR_CACHE_KEY = "17d419b50493d271"

RUN_KEY = "a1b2c3d4e5f60718"
CACHE_KEY = "0123456789abcdef"
LATER_RUN_KEY = "fedcba9876543210"
NODE_BUDGET = 42.0
INVENTED = "PROPULSE-INVENTED-CLAIM: led a team of twelve engineers."
DEEP = "PostgreSQL"  # in the persona's first position only
ENGLISH_SUMMARY = (
    f"{ADAPTED_MARKER} Architect of the data platforms that the teams in the group use.",
    "Builds the retrieval systems on managed cloud services for the teams who run them.",
)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def invented_document() -> CvDocument:
    """The adapted CV with one bullet no fact of the CV supports."""
    doc = adapted_document()
    first, *rest = doc.experience
    changed = first.model_copy(update={"bullets": (*first.bullets, INVENTED)})
    return doc.model_copy(update={"experience": (changed, *rest)})


def unsupported(messages: Sequence[ChatMessage]) -> BaseModel:
    """A faithful extraction, except that the invented bullet gets no source."""
    items = items_of(messages)
    invented = {item.id for item in items if item.text == INVENTED}
    claims = tuple(
        claim.model_copy(update={"sources": ()}) if claim.id in invented else claim
        for claim in pairing(items).claims
    )
    return ClaimExtraction(claims=claims)


def deep_document() -> CvDocument:
    """The adapted CV with the first position's ``PostgreSQL`` moved to the second one."""
    doc = adapted_document()
    first, second = doc.experience
    kept = tuple(tech for tech in first.technologies if tech != DEEP)
    return doc.model_copy(
        update={
            "experience": (
                first.model_copy(update={"technologies": kept}),
                second.model_copy(update={"technologies": (*second.technologies, DEEP)}),
            )
        }
    )


def gated_with(rig: Rig, candidate: CvDocument) -> GatedAttempt:
    return rig.stage.gate(rig.stage.inputs_of(rig.offer), candidate, RUN_KEY)


# --------------------------------------------------------------------------- versions pinned


def test_the_versions_and_the_cache_key_are_unchanged() -> None:
    rig = Rig(adapted_document())
    english = rig.offer.model_copy(update={"id": PINNED_OFFER_ID})
    french = rig.offer.model_copy(update={"id": PINNED_FR_OFFER_ID})
    rig.scores.add(score_in(english.id))
    rig.scores.add(score_in(french.id, "fr"))

    assert rig.stage.prompt_version == PINNED_PROMPT_VERSION
    assert rig.stage.config_version == PINNED_CONFIG_VERSION
    assert rig.stage.cache_key(english) == PINNED_CACHE_KEY
    assert rig.stage.cache_key(french) == PINNED_FR_CACHE_KEY


# --------------------------------------------------------------------------- inputs_of


def test_inputs_of_returns_the_offer_the_language_and_the_cv_without_a_call() -> None:
    rig = Rig(language="fr")

    inputs = rig.stage.inputs_of(rig.offer)

    assert isinstance(inputs, AdaptInputs)
    assert (inputs.offer_id, inputs.description) == (rig.offer.id, OFFER_TEXT)
    assert (inputs.target_language, inputs.cv_version) == ("fr", 1)
    assert inputs.cv_document == faithful_document()
    assert rig.gateway.calls == []


def _unhydrated(rig: Rig) -> Offer:
    return rig.offer.model_copy(update={"hydration": "snippet_only"})


def _unscored(rig: Rig) -> Offer:
    return offer(description=OFFER_TEXT)


def _no_cv(rig: Rig) -> Offer:
    rig.inputs.versions = []
    return rig.offer


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        (_unhydrated, OfferNotHydrated),
        (_unscored, OfferNotScored),
        (_no_cv, NoCvImported),
    ],
)
def test_inputs_of_raises_on_a_missing_precondition_without_an_entry(
    sink: RecordingSink, setup: Callable[[Rig], Offer], error: type[Exception]
) -> None:
    rig = Rig()
    target = setup(rig)

    with pytest.raises(error):
        rig.stage.inputs_of(target)

    assert rig.gateway.calls == []
    assert sink.events() == []


# --------------------------------------------------------------------------- generate_candidate


def test_generate_candidate_calls_the_adapter_with_the_messages_and_keeps_the_header() -> None:
    rig = Rig(adapted_document(rewrite_header=True))
    inputs = rig.stage.inputs_of(rig.offer)
    messages = [
        ChatMessage(role="system", content="the system prompt"),
        ChatMessage(role="user", content="the user turn"),
    ]

    candidate = rig.stage.generate_candidate(inputs, messages, RUN_KEY)

    assert rig.gateway.calls == [(LlmRole.CV_ADAPTER, messages, CvDocument, BUDGET, RUN_KEY)]
    assert candidate.header == faithful_document().header
    assert candidate == adapted_document()


# --------------------------------------------------------------------------- gate


def test_generate_candidate_takes_a_node_role_and_budget() -> None:
    rig = Rig()
    rig.gateway.script(LlmRole.ENSEMBLE_ATS, adapted_document(rewrite_header=True))
    inputs = rig.stage.inputs_of(rig.offer)
    messages = [ChatMessage(role="user", content="the ATS node's turn")]

    candidate = rig.stage.generate_candidate(
        inputs, messages, RUN_KEY, role=LlmRole.ENSEMBLE_ATS, budget_s=NODE_BUDGET
    )

    assert rig.gateway.calls == [(LlmRole.ENSEMBLE_ATS, messages, CvDocument, NODE_BUDGET, RUN_KEY)]
    assert candidate.header == faithful_document().header


def test_gate_puts_the_header_back_before_the_extractor_sees_the_candidate() -> None:
    rig = Rig()
    rewritten = adapted_document(rewrite_header=True)

    gated = gated_with(rig, rewritten)

    assert gated.output.header == faithful_document().header
    assert gated.output == adapted_document()
    [(_, messages, _, _, _)] = rig.gateway.calls
    assert "Someone Else" not in messages[-1].content
    assert gated.passed


def test_gate_passes_a_faithful_candidate_with_one_extractor_call() -> None:
    rig = Rig()

    gated = gated_with(rig, adapted_document())

    assert gated.passed and gated.usable and not gated.flagged
    assert gated.output == adapted_document()
    [(role, messages, schema, budget, key)] = rig.gateway.calls
    assert (role, schema, budget, key) == (
        LlmRole.CLAIM_EXTRACTOR,
        ClaimExtraction,
        EXTRACTOR_BUDGET,
        RUN_KEY,
    )
    assert adapted_document().summary[0] in {item.text for item in items_of(messages)}


def test_gate_fails_a_fabricated_claim() -> None:
    rig = Rig(extractor=(unsupported,))

    gated = gated_with(rig, invented_document())

    assert not gated.verdict.passed and not gated.usable
    assert [finding.text for finding in gated.verdict.fabrications] == [INVENTED]


def test_gate_fails_a_dropped_required_claim() -> None:
    rig = Rig()
    doc = adapted_document()
    first, *rest = doc.experience
    shorter = doc.model_copy(
        update={"experience": (first.model_copy(update={"bullets": first.bullets[:1]}), *rest)}
    )
    kept = next(b for b in faithful_document().experience[0].bullets if b not in first.bullets[:1])
    rig.inputs.set_required(fingerprint(kept), True)

    gated = gated_with(rig, shorter)

    assert not gated.verdict.passed and not gated.usable
    assert [(claim.kind, claim.text) for claim in gated.verdict.drops] == [(ClaimKind.BULLET, kept)]


def test_gate_flags_a_tone_violation() -> None:
    rig = Rig()
    dirty = adapted_document().model_copy(
        update={"summary": (f"{ADAPTED_MARKER} Passionate architect of retrieval platforms.",)}
    )

    gated = gated_with(rig, dirty)

    assert gated.usable and gated.flagged and not gated.passed
    assert ToneRule.BANNED_PHRASE in {item.rule for item in gated.tone.violations}


def test_gate_flags_a_missing_keyword() -> None:
    rig = Rig(matched=(DEEP,))

    gated = gated_with(rig, deep_document())

    assert gated.usable and gated.flagged
    assert gated.missing == (DEEP,)


def test_gate_fails_a_wrong_language() -> None:
    rig = Rig(language="fr")
    english = adapted_document().model_copy(update={"summary": ENGLISH_SUMMARY})

    gated = gated_with(rig, english)

    assert gated.detected == "en"
    assert not gated.usable and not gated.passed


# --------------------------------------------------------------------------- persist


def test_persist_stores_a_usable_attempt_as_an_adaptation() -> None:
    rig = Rig()
    inputs = rig.stage.inputs_of(rig.offer)
    gated = gated_with(rig, adapted_document())

    stored = rig.stage.persist(rig.offer, inputs, gated, RUN_KEY, CACHE_KEY)

    assert isinstance(stored, Adaptation)
    assert rig.adaptations.rows == [stored] and rig.rejections.rows == []
    assert (stored.run_key, stored.cache_key, stored.offer_id) == (RUN_KEY, CACHE_KEY, rig.offer.id)
    assert stored.cv_document == adapted_document()
    assert stored.prompt_version == rig.stage.prompt_version


def test_persist_stores_an_unusable_attempt_as_a_rejection() -> None:
    rig = Rig(extractor=(unsupported,))
    inputs = rig.stage.inputs_of(rig.offer)
    gated = gated_with(rig, invented_document())

    stored = rig.stage.persist(rig.offer, inputs, gated, RUN_KEY, CACHE_KEY)

    assert isinstance(stored, Rejection)
    assert rig.rejections.rows == [stored] and rig.adaptations.rows == []
    assert (stored.run_key, stored.cache_key) == (RUN_KEY, CACHE_KEY)
    assert [finding.text for finding in stored.findings] == [INVENTED]
    assert stored.prompt_version == rig.stage.prompt_version


def _tone_dirty() -> CvDocument:
    return adapted_document().model_copy(
        update={"summary": (f"{ADAPTED_MARKER} Passionate architect of retrieval platforms.",)}
    )


def test_persist_keeps_a_clean_adaptation_over_a_flagged_attempt() -> None:
    rig = Rig()
    inputs = rig.stage.inputs_of(rig.offer)
    clean = rig.stage.persist(
        rig.offer, inputs, gated_with(rig, adapted_document()), RUN_KEY, CACHE_KEY
    )
    assert isinstance(clean, Adaptation)
    flagged = gated_with(rig, _tone_dirty())

    kept = rig.stage.persist(rig.offer, inputs, flagged, LATER_RUN_KEY, CACHE_KEY)

    assert kept == KeptClean(current=clean)
    assert rig.adaptations.rows == [clean] and rig.rejections.rows == []


def test_persist_stores_a_flagged_attempt_when_no_clean_one_is_current() -> None:
    rig = Rig()
    inputs = rig.stage.inputs_of(rig.offer)
    flagged = gated_with(rig, _tone_dirty())

    stored = rig.stage.persist(rig.offer, inputs, flagged, RUN_KEY, CACHE_KEY)

    assert isinstance(stored, Adaptation) and stored.flagged
    assert rig.adaptations.rows == [stored]


def test_gated_attempt_retries_like_run_and_stores_nothing(sink: RecordingSink) -> None:
    french = adapted_document().model_copy(update={"summary": FRENCH_SUMMARY})
    rig = Rig(french, adapted_document())
    inputs = rig.stage.inputs_of(rig.offer)

    gated = rig.stage.gated_attempt(rig.offer, inputs, RUN_KEY)

    assert gated.usable
    assert gated.output.summary == adapted_document().summary
    adapter_calls = [call for call in rig.gateway.calls if call[0] is LlmRole.CV_ADAPTER]
    assert len(adapter_calls) == 2  # the first attempt failed its language gate
    assert {call[4] for call in rig.gateway.calls} == {RUN_KEY}
    assert rig.adaptations.rows == []
    assert rig.rejections.rows == []
