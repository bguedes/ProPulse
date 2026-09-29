"""The matched keywords: which are required, the preparation, and the opening gate (story 3.6)."""

import pytest

from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.keywords import (
    KEYWORDS_VERSION,
    MAX_KEYWORDS,
    missing_in_opening,
    occurs,
    opening_texts,
    prepare,
    required_keywords,
)
from tests.fixtures.cv.persona import faithful_document


def _with_entries(*entries: ExperienceEntry, summary: tuple[str, ...] = ()) -> CvDocument:
    return faithful_document().model_copy(update={"experience": entries, "summary": summary})


# ------------------------------------------------------------------------------------ matching


@pytest.mark.parametrize(
    ("keyword", "text", "found"),
    [
        ("RAG", "Built RAG pipelines.", True),
        ("rag", "Built RAG pipelines.", True),
        ("RAG", "Leveraged retrieval.", False),  # inside a word
        ("RAG", "Built (RAG) pipelines.", True),
        ("C++", "Wrote C++ services.", True),
        (".NET", "Ported to .NET 8.", True),
        ("machine learning", "Applied machine\n  learning to logs.", True),
        ("Données", "Plateforme de DONNÉES.", True),
        ("Ré-ingénierie", "Pilotage de la ré‑ingénierie.", True),  # a non-breaking hyphen
        ("Kubernetes", "Kubernetes-native platform.", True),
        ("", "Anything.", False),
        ("   ", "Anything.", False),
    ],
)
def test_a_keyword_matches_normalised_on_word_boundaries(
    keyword: str, text: str, found: bool
) -> None:
    assert occurs(keyword, (text,)) is found


def test_the_version_is_named() -> None:
    assert KEYWORDS_VERSION.startswith("keywords-")


# ---------------------------------------------------------------------------- required keywords

ENGLISH_SUMMARY = (
    "Architect of the data platforms that the teams in the group use with confidence.",
    "Led the move of the analytics stack to the cloud and cut its costs by a third.",
)


def test_only_matched_keywords_the_opening_holds_are_required() -> None:
    cv = faithful_document()

    required = required_keywords(("Kubernetes", "RAG", "Spark", "retrieval"), cv, "en")

    assert required == ("Kubernetes", "retrieval")  # RAG is absent, Spark only in an older entry


@pytest.mark.parametrize(
    "keyword",
    [
        "Spark",  # an older entry's technology
        "streaming pipelines",  # an older entry's bullet
        "Computer Science",  # education
        "Certified Cloud Architect",  # a certification
        "Cloud Data Architect",  # the headline
        "German",  # a language
        "example.com",  # a contact
    ],
)
def test_a_keyword_held_outside_the_opening_is_not_required(keyword: str) -> None:
    assert required_keywords((keyword,), faithful_document(), "en") == ()


def test_the_first_entry_role_counts() -> None:
    assert required_keywords(("Data Architect",), faithful_document(), "en") == ("Data Architect",)


def test_matched_keywords_are_filtered_first_then_taken_five() -> None:
    matched = ("Spark", "Nope", "Python", "Kubernetes", "PostgreSQL", "retrieval", "batch", "data")

    required = required_keywords(matched, faithful_document(), "en")

    assert MAX_KEYWORDS == 5
    assert required == ("Python", "Kubernetes", "PostgreSQL", "retrieval", "batch")


def test_a_repeated_keyword_is_required_once() -> None:
    required = required_keywords(("Python", "python", "PYTHON"), faithful_document(), "en")

    assert required == ("Python",)


def test_no_matched_keyword_requires_nothing() -> None:
    assert required_keywords((), faithful_document(), "en") == ()


def test_a_translated_adaptation_requires_only_the_first_entry_technologies() -> None:
    entry = ExperienceEntry(
        employer="E", role="RAG Lead", technologies=("Python",), bullets=("Built RAG pipelines.",)
    )
    cv = _with_entries(entry, summary=ENGLISH_SUMMARY)  # detected as English

    assert required_keywords(("RAG", "Python", "cloud"), cv, "fr") == ("Python",)
    assert required_keywords(("RAG", "Python", "cloud"), cv, "en") == ("RAG", "Python", "cloud")


def test_an_undetermined_cv_keeps_every_required_keyword() -> None:
    cv = faithful_document()  # too little prose to detect a language

    assert required_keywords(("retrieval", "Python"), cv, "fr") == ("retrieval", "Python")


# ------------------------------------------------------------------------------- short keywords


@pytest.mark.parametrize(
    ("keyword", "text", "found"),
    [
        ("Go", "Wrote Go services.", True),
        ("Go", "We go live monthly.", False),
        ("Go", "Golang services.", False),
        ("go", "Wrote Go services.", False),
        ("R", "Models in R and Python.", True),
        ("R", "Ran r/place bots.", False),
        ("C", "Firmware in C and C++.", True),
        ("C", "c'est la vie", False),
        ("C#", "Services in C# and F#.", True),
        ("AI", "AI platform.", True),
        ("AI", "Ai-je raison ?", False),
        ("Ｇｏ", "Wrote Go services.", True),  # NFKC folds full-width letters
    ],
)
def test_a_short_keyword_matches_case_sensitively(keyword: str, text: str, found: bool) -> None:
    assert occurs(keyword, (text,)) is found


# -------------------------------------------------------------------------------- preparation


def test_bullets_holding_a_keyword_move_first_and_stay_stable() -> None:
    entry = ExperienceEntry(employer="E", role="R", bullets=("a", "b uses RAG", "c", "d on RAG"))

    prepared = prepare(_with_entries(entry), ("RAG",))

    assert prepared.experience[0].bullets == ("b uses RAG", "d on RAG", "a", "c")


def test_technologies_and_summary_sentences_move_likewise() -> None:
    entry = ExperienceEntry(employer="E", role="R", technologies=("Java", "Spark", "Docker"))
    cv = _with_entries(entry, summary=("One.", "Runs Docker fleets.", "Two."))

    prepared = prepare(cv, ("Docker", "Spark"))

    assert prepared.experience[0].technologies == ("Spark", "Docker", "Java")
    assert prepared.summary == ("Runs Docker fleets.", "One.", "Two.")


def test_entries_education_certifications_and_header_keep_their_order() -> None:
    older = ExperienceEntry(employer="Old", role="R", bullets=("RAG work",))
    newer = ExperienceEntry(employer="New", role="R", bullets=("other work",))
    cv = _with_entries(newer, older)

    prepared = prepare(cv, ("RAG",))

    assert [entry.employer for entry in prepared.experience] == ["New", "Old"]
    assert prepared.header == cv.header
    assert prepared.education == cv.education
    assert prepared.certifications == cv.certifications
    assert prepared.languages == cv.languages


def test_preparation_adds_nothing_and_leaves_the_source_alone() -> None:
    cv = faithful_document()

    prepared = prepare(cv, ("Spark", "RAG"))

    assert cv == faithful_document()
    assert sorted(prepared.experience[1].technologies) == sorted(cv.experience[1].technologies)
    assert "RAG" not in prepared.model_dump_json()


def test_no_keyword_prepares_nothing() -> None:
    cv = faithful_document()

    assert prepare(cv, ()) is cv


# ------------------------------------------------------------------------------ the opening gate


def test_the_opening_is_the_summary_and_the_first_entry() -> None:
    first = ExperienceEntry(employer="Emp", role="Role", technologies=("T",), bullets=("B",))
    second = ExperienceEntry(employer="Other", role="Deep", bullets=("Deeper",))

    texts = opening_texts(_with_entries(first, second, summary=("S",)))

    assert texts == ("S", "Role", "B", "T")


def test_keywords_surfaced_in_the_summary_pass() -> None:
    cv = _with_entries(summary=("Builds RAG and LLM platforms.",))

    assert missing_in_opening(cv, ("RAG", "LLM")) == ()


def test_a_keyword_only_deep_in_the_cv_is_missing() -> None:
    first = ExperienceEntry(employer="A", role="Architect", bullets=("Python work.",))
    third = ExperienceEntry(employer="C", role="Engineer", technologies=("Docker",))
    cv = _with_entries(first, first, third, summary=("Architect.",))

    assert missing_in_opening(cv, ("Python", "Docker")) == ("Docker",)


def test_the_first_entry_role_counts_and_the_employer_does_not() -> None:
    first = ExperienceEntry(employer="Kubernetes Inc", role="Spark Lead")

    assert missing_in_opening(_with_entries(first), ("Spark", "Kubernetes")) == ("Kubernetes",)


def test_an_empty_cv_misses_every_keyword_in_order() -> None:
    assert missing_in_opening(_with_entries(), ("B", "A")) == ("B", "A")
