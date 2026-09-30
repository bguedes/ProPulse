"""The answers' claim check (retro 3, S1): sentences numbered, experience claims diffed, pure."""

import pytest

from propulse.domain.claim_diff import (
    ANSWER_COMPARATOR_VERSION,
    COMPARATOR_VERSION,
    FABRICATION_REASONS,
    AnswerClaimDiff,
    InventedClaim,
    SentenceClaim,
    SentenceExtraction,
    SentenceItem,
    cv_name_text,
    diff_answers,
    entry_digit_runs,
    sentence_items,
)
from propulse.domain.claims import derive_claims, position_employers
from propulse.domain.tone import sentences
from tests.fixtures.cv.persona import faithful_document

CANONICAL = derive_claims(faithful_document())
EMPLOYERS = position_employers(faithful_document())
LEAD = "Lead Data Architect — Example Corp (01/2021 - today)"
COSTS = "Cut batch costs by 30% through workload consolidation."
COVER = "Cover letter"
WHY = "Why us"


def _claim(text: str) -> str:
    return next(claim.fingerprint for claim in CANONICAL.claims if claim.text == text)


def _reading(*claims: tuple[int, bool, tuple[str, ...]]) -> SentenceExtraction:
    return SentenceExtraction(
        claims=tuple(
            SentenceClaim(id=number, experience=experience, sources=sources)
            for number, experience, sources in claims
        )
    )


ENTRY_DIGITS = entry_digit_runs(faithful_document())
CERTIFICATE = "Certified Cloud Architect"
DEGREE = "MSc Computer Science \u2014 Example University"


CV_TEXT = cv_name_text(faithful_document())


def _diff(items: tuple[SentenceItem, ...], extraction: SentenceExtraction) -> AnswerClaimDiff:
    return diff_answers(
        CANONICAL,
        items,
        extraction,
        employers=EMPLOYERS,
        entry_digits=ENTRY_DIGITS,
        cv_text=CV_TEXT,
    )


def _named(
    experience: bool, sources: tuple[str, ...], names: tuple[str, ...]
) -> SentenceExtraction:
    return SentenceExtraction(
        claims=(SentenceClaim(id=1, experience=experience, sources=sources, names=names),)
    )


def _items(*texts: str, field: str = COVER) -> tuple[SentenceItem, ...]:
    return sentence_items([(field, " ".join(texts))])


def test_the_cv_comparator_version_is_kept_and_answers_have_their_own() -> None:
    assert COMPARATOR_VERSION == "claim-diff-2"
    assert ANSWER_COMPARATOR_VERSION == "answer-diff-3"


def test_sentences_follow_the_tone_gate_s_sentence_end() -> None:
    text = (
        'I cut costs by 30%. Why? "Because it mattered."\n'
        "A paragraph\nwrapped on two lines.\n\n- A bullet, no stop\n2. Another one. …"
    )

    assert sentences(text) == (
        "I cut costs by 30%.",
        "Why?",
        '"Because it mattered."',
        "A paragraph wrapped on two lines.",
        "A bullet, no stop",
        "Another one.",
    )
    assert sentences("") == ()
    assert sentences("- \n...\n") == ()


def test_sentence_items_are_numbered_across_answers_with_their_field() -> None:
    items = sentence_items([(COVER, "One. Two."), (WHY, "Three.")])

    assert [(item.id, item.field, item.text) for item in items] == [
        (1, COVER, "One."),
        (2, COVER, "Two."),
        (3, WHY, "Three."),
    ]


def test_a_sourced_experience_sentence_passes() -> None:
    items = _items("I cut batch costs by 30% through consolidation.")

    result = _diff(items, _reading((1, True, (_claim(COSTS),))))

    assert result == AnswerClaimDiff(passed=True)


def test_an_experience_sentence_without_a_source_is_invented() -> None:
    items = _items("I built pipelines on AWS and Azure.")

    result = _diff(items, _reading((1, True, ())))

    assert not result.passed
    assert result.for_field(COVER) == (
        InventedClaim(text="I built pipelines on AWS and Azure.", reason="no_source"),
    )
    assert result.for_field(WHY) == ()


def test_an_unknown_fingerprint_is_an_unknown_source() -> None:
    items = _items("I cut batch costs by 30%.")

    result = _diff(items, _reading((1, True, ("deadbeefdeadbeef",))))

    assert [f.claim.reason for f in result.findings] == ["unknown_source"]


def test_an_inflated_number_differs() -> None:
    items = _items("I cut batch costs by 40%.")

    result = _diff(items, _reading((1, True, (_claim(COSTS),))))

    assert [f.claim.reason for f in result.findings] == ["numbers_differ"]


def test_a_sentence_that_is_no_experience_claim_is_not_checked() -> None:
    items = _items("I am based in Paris.", "Acme builds 40 search products.")

    result = _diff(items, _reading((1, False, ()), (2, False, ("x",))))

    assert result.passed


def test_a_sentence_the_extractor_omitted_is_not_extracted() -> None:
    items = _items("I am based in Paris.", "I led 40 engineers.")

    result = _diff(items, _reading((1, False, ()), (99, True, ())))

    assert [(f.field, f.claim.text, f.claim.reason) for f in result.findings] == [
        (COVER, "I led 40 engineers.", "not_extracted")
    ]


def test_a_sentence_equal_to_a_claim_passes_without_the_model() -> None:
    result = _diff(_items(COSTS), SentenceExtraction())

    assert result.passed


def test_a_repeated_id_is_an_experience_claim_when_any_reading_says_so() -> None:
    items = _items("I cut batch costs by 30%.")

    omitted = _diff(items, _reading((1, False, ()), (1, True, ())))
    merged = _diff(items, _reading((1, True, ()), (1, False, (_claim(COSTS),))))

    assert [f.claim.reason for f in omitted.findings] == ["no_source"]
    assert merged.passed


def test_no_drop_is_counted() -> None:
    result = _diff((), SentenceExtraction())

    assert result.passed and result.findings == ()


def test_reason_counts_hold_every_reason() -> None:
    items = _items("I led 40 engineers.", "I used Kafka.")

    result = _diff(items, _reading((1, True, ()), (2, True, ("f" * 16,))))

    counts = result.reason_counts()
    assert set(counts) == set(FABRICATION_REASONS)
    assert (counts["no_source"], counts["unknown_source"], counts["numbers_differ"]) == (1, 1, 0)


@pytest.mark.parametrize(
    ("text", "source", "names", "passed"),
    [
        ("At Google I cut costs as Lead Data Architect.", LEAD, ("Google",), False),
        ("As Lead Data Architect at Example Corp I cut costs.", LEAD, ("Example Corp",), True),
        ("I built the platform on Terraform.", "Kubernetes", ("Terraform",), False),
        ("I built the platform on Kubernetes.", "Kubernetes", ("Kubernetes",), True),
    ],
)
def test_every_listed_name_must_appear_in_the_cv(
    text: str, source: str, names: tuple[str, ...], passed: bool
) -> None:
    result = _diff(_items(text), _named(True, (_claim(source),), names))

    assert result.passed is passed
    assert [f.claim.reason for f in result.findings] == ([] if passed else ["name_differs"])


LIVE_CLOUDS = (
    "My work has involved designing multi-cloud architectures on AWS, Azure and OCI, using "
    "Python, Kubernetes and PostgreSQL to build scalable pipelines."
)


@pytest.mark.parametrize(
    "names",
    [("AWS", "Azure", "OCI", "Python", "Kubernetes", "PostgreSQL"), ()],
)
def test_the_live_multi_cloud_sentence_is_a_name_difference(names: tuple[str, ...]) -> None:
    result = _diff(_items(LIVE_CLOUDS), _named(True, (_claim("Kubernetes"),), names))

    assert [f.claim.reason for f in result.findings] == ["name_differs"]


def test_a_faithful_sentence_naming_cv_technologies_passes() -> None:
    text = "I built pipelines with Python, Kubernetes and PostgreSQL."
    names = ("Python", "Kubernetes", "PostgreSQL")

    assert _diff(_items(text), _named(True, (_claim("Kubernetes"),), names)).passed


def test_a_paraphrase_without_the_employer_s_name_passes() -> None:
    text = "At my current company I cut batch costs by 30%."

    assert _diff(_items(text), _named(True, (_claim(LEAD), _claim(COSTS)), ())).passed


def test_an_employer_sentence_naming_the_offer_s_company_is_not_flagged() -> None:
    text = "Acme runs its platform on AWS and Snowflake."

    assert _diff(_items(text), _named(False, (), ("Acme", "AWS", "Snowflake"))).passed


def test_names_match_whole_words_after_punctuation() -> None:
    text = "I shipped services on Kubernetes-based clusters."

    assert _diff(_items(text), _named(True, (_claim("Kubernetes"),), ("Kubernetes",))).passed
    assert "kubernetes" in cv_name_text(faithful_document())


@pytest.mark.parametrize(
    "text",
    [
        "I cut costs by 40%.",  # a digit run
        "We ran the platform at Example Corp.",  # a canonical employer
        "My team moved everything to Spark.",  # a canonical technology
        "Our pipelines served 12 teams.",
        "J'ai dirigé 12 personnes.",  # French first person
    ],
)
def test_a_first_person_sentence_with_a_number_or_known_name_is_checked_anyway(
    text: str,
) -> None:
    result = _diff(_items(text), _reading((1, False, ())))

    assert [f.claim.reason for f in result.findings] == ["no_source"]


@pytest.mark.parametrize(
    "text",
    [
        "I want to join a team that ships retrieval products.",  # motivation, no fact
        "Acme serves 40 countries with Spark.",  # the employer's facts, no first person
        "Your team uses Kubernetes daily.",
    ],
)
def test_a_motivation_or_employer_sentence_stays_exempt(text: str) -> None:
    assert _diff(_items(text), _reading((1, False, ()))).passed


def test_the_claim_splitter_keeps_abbreviations_inside_a_sentence() -> None:
    text = "I used tools, e.g. Spark. We served the U.S. and Dr. Smith vs. others. Done etc. Next."

    assert sentences(text) == (
        "I used tools, e.g. Spark.",
        "We served the U.S. and Dr. Smith vs. others.",
        "Done etc. Next.",
    )
    assert sentences("It is approx. 30% i.e. a third.") == ("It is approx. 30% i.e. a third.",)


LIVE = (
    "I hold a Certified Cloud Architect credential from Example Cloud (2022) and an MSc in "
    "Computer Science from Example University (2014\u20112016)."
)


def test_the_years_of_a_credential_s_cv_entry_support_an_answer() -> None:
    sources = (_claim(CERTIFICATE), _claim(DEGREE))

    result = _diff(_items(LIVE), _reading((1, True, sources)))

    assert result.passed


@pytest.mark.parametrize(
    ("text", "source"),
    [
        ("I hold the Certified Cloud Architect credential since 2019.", CERTIFICATE),
        (
            "I built a retrieval platform serving 400 teams.",
            "Designed a retrieval platform serving 40 teams.",
        ),
        ("I studied at Example University from 2014 to 2018.", DEGREE),
    ],
)
def test_a_number_beyond_the_entry_still_differs(text: str, source: str) -> None:
    result = _diff(_items(text), _reading((1, True, (_claim(source),))))

    assert [f.claim.reason for f in result.findings] == ["numbers_differ"]


def test_without_entry_digits_the_claim_text_alone_supports_numbers() -> None:
    sources = (_claim(CERTIFICATE), _claim(DEGREE))

    result = diff_answers(
        CANONICAL, _items(LIVE), _reading((1, True, sources)), employers=EMPLOYERS
    )

    assert [f.claim.reason for f in result.findings] == ["numbers_differ"]


def test_entry_digit_runs_follow_each_claim_s_cv_entry() -> None:
    assert ENTRY_DIGITS[_claim(CERTIFICATE)] == frozenset({"2022"})
    assert ENTRY_DIGITS[_claim(DEGREE)] == frozenset({"2014", "2016"})
    assert ENTRY_DIGITS[_claim(LEAD)] == frozenset({"01", "2021"})
    assert set(ENTRY_DIGITS) == {claim.fingerprint for claim in CANONICAL.claims}
