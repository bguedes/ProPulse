"""The deterministic language check (story 3.6, AD-31): function words, counted."""

import pytest

from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.language import (
    ENGLISH_WORDS,
    FRENCH_WORDS,
    HOMOGRAPHS,
    LANGUAGE_VERSION,
    MIN_HITS,
    check_cv,
    counts,
    cv_sections,
    cv_texts,
    detect,
)
from tests.fixtures.cv.persona import faithful_document

ENGLISH = (
    "Architect of the data platforms that the teams in the group use with confidence.",
    "Led the move of the analytics stack to the cloud and cut its costs by a third.",
)
FRENCH = (
    "Architecte des plateformes de données que les équipes du groupe utilisent avec confiance.",
    "A piloté la migration de la pile analytique vers le cloud et réduit ses coûts d'un tiers.",
)
MIXED_FRENCH = (
    "Conception d'une plateforme RAG sur Kubernetes avec LangChain, Qdrant et Docker.",
    "Mise en place des pipelines Spark et Airflow pour les équipes Data Science du groupe.",
    "Design of the platform.",
)


def test_the_word_lists_share_no_word() -> None:
    assert not ENGLISH_WORDS & FRENCH_WORDS


def test_frequent_homographs_count_for_neither_language() -> None:
    listed = {"a", "an", "as", "or", "but", "on", "plus", "en", "par", "sans", "sa", "son", "i"}

    assert listed <= HOMOGRAPHS
    assert not HOMOGRAPHS & (ENGLISH_WORDS | FRENCH_WORDS)
    assert counts(("un an de plus, but atteint par sa fin, or on a",)) == (0, 2)  # un, de


def test_the_version_and_threshold_are_named() -> None:
    assert LANGUAGE_VERSION.startswith("language-")
    assert MIN_HITS == 8


def test_english_prose_is_english() -> None:
    assert detect(ENGLISH) == "en"


def test_french_prose_is_french() -> None:
    assert detect(FRENCH) == "fr"


def test_french_prose_with_english_tech_names_is_french() -> None:
    assert detect(MIXED_FRENCH) == "fr"


def test_too_little_text_is_undetermined() -> None:
    assert detect(("Built RAG pipelines.", "Cut costs by 30%.", "Led the team.")) is None


def test_no_text_is_undetermined() -> None:
    assert detect(()) is None


def test_a_language_needs_twice_the_other() -> None:
    english = "the and of to with for in is"  # 8 English hits
    french = "le la les des du de et"  # 7 French hits

    assert detect((english, french)) is None
    assert detect((english, "le la les")) == "en"


def test_the_threshold_is_inclusive() -> None:
    assert detect(("the and of to with for in is",)) == "en"
    assert detect(("the and of to with for in",)) is None


def test_case_accents_and_curly_apostrophes_count() -> None:
    assert counts(("THE And", "Été OÙ Très")) == (2, 3)
    assert counts(("l’architecture d’entreprise qu’elle",)) == (0, 4)


def test_elisions_count_only_at_a_word_start() -> None:
    assert counts(("don't company's clients'",)) == (0, 0)
    assert counts(("l'équipe jusqu'ici",)) == (0, 2)


def test_words_are_whole_tokens() -> None:
    assert counts(("theory andante lesson desk",)) == (0, 0)


def test_the_cv_check_reads_the_summary_and_the_bullets_only() -> None:
    entry = ExperienceEntry(
        employer="Le Groupe de la Banque et des Assurances",
        role="Head of the Data and the Cloud",
        technologies=("the", "and", "of", "to", "with", "for", "in", "is"),
        bullets=("B1",),
    )
    cv = faithful_document().model_copy(update={"summary": ("S1",), "experience": (entry,)})

    assert cv_texts(cv) == ("S1", "B1")
    assert check_cv(cv, "fr") is None


def _cv(summary: tuple[str, ...]) -> CvDocument:
    return faithful_document().model_copy(update={"summary": summary})


@pytest.mark.parametrize(
    ("summary", "target", "mismatch"),
    [
        (ENGLISH, "en", None),
        (ENGLISH, "fr", "en"),
        (FRENCH, "fr", None),
        (FRENCH, "en", "fr"),
        (MIXED_FRENCH, "fr", None),
        (("Short.",), "fr", None),
    ],
)
def test_the_cv_check_names_only_a_mismatching_language(
    summary: tuple[str, ...], target: str, mismatch: str | None
) -> None:
    assert check_cv(_cv(summary), target) == mismatch  # type: ignore[arg-type]


ENGLISH_BULLETS = (
    "Moved the data of the group to the cloud with the platform team.",
    "Cut the costs of the stack by a third in the first year.",
)


def _entry(*bullets: str) -> ExperienceEntry:
    return ExperienceEntry(employer="E", role="R", bullets=bullets)


def test_the_sections_are_the_summary_then_each_entry_bullets() -> None:
    cv = faithful_document().model_copy(
        update={"summary": ("S",), "experience": (_entry("A", "B"), _entry("C"))}
    )

    assert cv_sections(cv) == (("S",), ("A", "B"), ("C",))


def test_a_french_summary_over_english_bullets_is_a_mismatch() -> None:
    cv = faithful_document().model_copy(
        update={"summary": FRENCH, "experience": (_entry(*ENGLISH_BULLETS),)}
    )

    assert detect(cv_texts(cv)) is None  # the whole CV, detected at once, would pass
    assert check_cv(cv, "fr") == "en"


def test_an_english_older_entry_under_a_french_cv_is_a_mismatch() -> None:
    cv = faithful_document().model_copy(
        update={
            "summary": FRENCH,
            "experience": (_entry("Plateforme RAG."), _entry(*ENGLISH_BULLETS)),
        }
    )

    assert check_cv(cv, "fr") == "en"


def test_undetermined_sections_pass() -> None:
    cv = faithful_document().model_copy(
        update={"summary": FRENCH, "experience": (_entry("Built RAG pipelines."),)}
    )

    assert check_cv(cv, "fr") is None
