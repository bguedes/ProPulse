"""The recruiter-facing tone gate (story 3.5): three rules, checked exactly, no model."""

import ast
import re
from pathlib import Path

import pytest

from propulse.domain import tone
from propulse.domain.cv import CvDocument, CvHeader, ExperienceEntry
from propulse.domain.tone import (
    BANNED_PHRASES,
    MAX_MEAN_WORDS,
    TONE_VERSION,
    ToneRule,
    ToneVerdict,
    ToneViolation,
    check_cv,
    check_text,
)
from tests.fixtures.cv.persona import faithful_document

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DENYLIST = REPO_ROOT / "frontend" / "src" / "copy" / "denylist.ts"


def cv(*bullets: str, summary: tuple[str, ...] = ()) -> CvDocument:
    """A CV whose one position holds ``bullets`` and whose summary is ``summary``."""
    return CvDocument(
        header=CvHeader(name="Alex Example", headline="Passionate \u2014 rockstar ninja"),
        summary=summary,
        experience=(
            ExperienceEntry(
                employer="Synergy Corp",
                role="Ninja \u2014 Rockstar Engineer",
                technologies=("Results-driven DB",),
                bullets=bullets,
            ),
        ),
    )


def rules(verdict: ToneVerdict) -> list[ToneRule]:
    return [violation.rule for violation in verdict.violations]


def words(count: int) -> str:
    return " ".join(["word"] * count)


# ------------------------------------------------------------------------------ clean text


def test_a_clean_cv_passes() -> None:
    verdict = check_cv(faithful_document())

    assert verdict.passed and verdict.violations == ()
    assert verdict.rule_counts() == {"banned_phrase": 0, "sentence_length": 0, "em_dash": 0}


def test_an_empty_text_and_an_empty_cv_pass() -> None:
    assert check_text("").passed
    assert check_text("   \n\n  ").passed
    assert check_cv(CvDocument(header=CvHeader(name="A"))).passed


def test_the_header_employers_roles_and_technologies_are_not_checked() -> None:
    assert check_cv(cv("Built streaming pipelines.")).passed


# ----------------------------------------------------------------------------- banned phrases


def test_a_banned_phrase_in_a_bullet_is_named() -> None:
    verdict = check_cv(cv("Passionate about data"))

    assert not verdict.passed
    [violation] = verdict.violations
    assert (violation.rule, violation.phrase) == (ToneRule.BANNED_PHRASE, "passionate")
    assert "passionate" in violation.detail


def test_a_banned_phrase_in_the_summary_is_named() -> None:
    verdict = check_cv(cv(summary=("A true rockstar of data platforms.",)))

    assert [(v.rule, v.phrase) for v in verdict.violations] == [
        (ToneRule.BANNED_PHRASE, "rockstar")
    ]


@pytest.mark.parametrize(
    "text",
    [
        "A compassionate lead.",
        "Scaled dynamically across regions.",
        "Ninjas and rockstars are not words here.",
        "Synergistic teams.",
        "Results driven by data.",
    ],
)
def test_a_substring_is_not_a_hit(text: str) -> None:
    assert check_text(text).passed


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("PASSIONATE engineer.", "passionate"),
        ("A Dynamic   Team\nPlayer.", "dynamic team player"),
        ("Very results-driven.", "results-driven"),
        ("Very results\u2011driven.", "results-driven"),
        ("I\u2019m thrilled to apply.", "I'm thrilled to"),
        ("In today\u2019s fast-paced world, data matters.", "in today's fast-paced world"),
        ("We delve into logs.", "delve into"),
        ("In the ever-evolving landscape of AI, we build.", "in the ever-evolving landscape of"),
        ("Drove synergy.", "synergy"),
    ],
)
def test_matching_ignores_case_whitespace_and_typography(text: str, phrase: str) -> None:
    verdict = check_text(text)

    assert [(v.rule, v.phrase) for v in verdict.violations] == [(ToneRule.BANNED_PHRASE, phrase)]


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("Architecte passionné par la donnée.", "passionné"),
        ("Architecte PASSIONNÉE par la donnée.", "passionnée"),
        ("Architecte passionne\u0301 par la donnée.", "passionné"),  # decomposed accent
        ("Un vrai rockstar.", "rockstar"),
        ("Un ninja du cloud.", "ninja"),
        ("Créer de la synergie.", "synergie"),
        ("Profil orienté résultats.", "orienté résultats"),
        ("Profil orientée   résultats.", "orientée résultats"),
        ("Je suis ravi de postuler.", "je suis ravi de"),
        ("Je suis ravie de postuler.", "je suis ravie de"),
        (
            "Dans un monde en constante évolution, tout change.",
            "dans un monde en constante évolution",
        ),
        (
            "Dans le paysage en constante évolution du cloud.",
            "dans le paysage en constante évolution",
        ),
        ("Plonger dans les données.", "plonger dans"),
    ],
)
def test_the_french_phrases_are_banned_whatever_the_language(text: str, phrase: str) -> None:
    verdict = check_text(text)

    assert (ToneRule.BANNED_PHRASE, phrase) in [(v.rule, v.phrase) for v in verdict.violations]


def test_passionne_without_its_accent_is_not_passionne() -> None:
    assert check_text("Il passionne les foules.").passed


def test_each_phrase_is_named_once_in_denylist_order() -> None:
    verdict = check_cv(cv("A ninja.", "Passionate lead.", "Another ninja."))

    assert [v.phrase for v in verdict.violations] == ["passionate", "ninja"]
    assert verdict.rule_counts()["banned_phrase"] == 2


def test_the_denylist_holds_the_prd_and_the_french_phrases() -> None:
    prd = {
        "passionate",
        "ninja",
        "rockstar",
        "dynamic team player",
        "results-driven",
        "synergy",
        "delve into",
        "I'm thrilled to",
        "in today's fast-paced world",
        "in the ever-evolving landscape of",
    }
    french = {
        "passionné",
        "passionnée",
        "passionnés",
        "passionnées",
        "rockstar",
        "ninja",
        "synergie",
        "orienté résultats",
        "orientée résultats",
        "je suis ravi de",
        "je suis ravie de",
        "je suis ravi d'",
        "je suis ravie d'",
        "dans un monde en constante évolution",
        "dans le paysage en constante évolution",
        "plonger dans",
    }
    assert set(BANNED_PHRASES) == prd | french
    assert len(BANNED_PHRASES) == len(set(BANNED_PHRASES))


# ---------------------------------------------------------------------------- sentence length


def test_a_long_summary_fails_with_the_mean() -> None:
    verdict = check_cv(cv(summary=(f"{words(31)}.", f"{words(31)}.")))

    [violation] = verdict.violations
    assert violation.rule is ToneRule.SENTENCE_LENGTH
    assert violation.phrase == "31.0"
    assert "31.0" in violation.detail and str(MAX_MEAN_WORDS) in violation.detail


def test_the_mean_is_over_all_checked_text() -> None:
    long_summary = (f"{words(35)}.",)

    assert not check_cv(cv(summary=long_summary)).passed
    assert check_cv(cv("Built it.", "Ran it.", summary=long_summary)).passed  # (35+2+2)/3 = 13


def test_a_mean_of_exactly_the_limit_passes() -> None:
    assert check_text(f"{words(MAX_MEAN_WORDS)}.").passed
    assert not check_text(f"{words(MAX_MEAN_WORDS + 1)}.").passed


@pytest.mark.parametrize(
    ("text", "passes"),
    [
        (f"{words(20)}. {words(20)}! {words(20)}?", True),
        (f"{words(20)} {words(20)}", False),  # no end: one sentence of 40
        (f"{words(20)}.{words(20)}", False),  # a period inside a token ends nothing
        (f"{words(20)}...  {words(20)}", True),
    ],
)
def test_sentences_end_on_a_stop_followed_by_whitespace_or_the_end(
    text: str, *, passes: bool
) -> None:
    assert check_text(text).passed is passes


def test_each_bullet_ends_a_sentence() -> None:
    bullets = [f"- {words(20)}", f"- {words(20)}"]

    assert check_text("\n".join(bullets)).passed
    assert check_cv(cv(words(20), words(20))).passed


def test_bullet_markers_and_dashes_are_not_words() -> None:
    assert check_text(f"1. {words(25)} -").passed


# ------------------------------------------------------------------------------------ em-dash


@pytest.mark.parametrize("dash", ["\u2014", "\u2015"])
def test_an_em_dash_in_a_bullet_names_the_bullet(dash: str) -> None:
    bullet = f"Built X {dash} cut Y"

    verdict = check_cv(cv(bullet))

    [violation] = verdict.violations
    assert (violation.rule, violation.phrase) == (ToneRule.EM_DASH, bullet)


def test_an_en_dash_or_a_hyphen_in_a_bullet_passes() -> None:
    assert check_cv(cv("Built X \u2013 cut Y", "Built X - cut Y")).passed


def test_an_em_dash_in_the_summary_passes_this_rule() -> None:
    assert check_cv(cv(summary=("Architect \u2014 ten years in data.",))).passed


def test_each_bullet_with_an_em_dash_is_named_once() -> None:
    first, second = "A \u2014 b", "C \u2014 d"

    verdict = check_cv(cv(first, second, first))

    assert [v.phrase for v in verdict.violations] == [first, second]
    assert verdict.rule_counts() == {"banned_phrase": 0, "sentence_length": 0, "em_dash": 2}


@pytest.mark.parametrize(
    "line",
    [
        "- Led a team \u2014 5 people",
        "* Led a team \u2014 5 people",
        "\u2022 Led a team \u2014 5 people",
        "1. Led a team \u2014 5 people",
        "  12) Led a team \u2014 5 people",
    ],
)
def test_an_answer_bullet_with_an_em_dash_fails(line: str) -> None:
    verdict = check_text(f"My last role.\n{line}\nThank you.")

    [violation] = verdict.violations
    assert (violation.rule, violation.phrase) == (ToneRule.EM_DASH, line.strip())


@pytest.mark.parametrize(
    "text",
    [
        "I led a team \u2014 five people \u2014 for two years.",
        "1.5 years \u2014 of platform work.",  # a decimal, not a numbered bullet
        "First paragraph.\n\nSecond \u2014 paragraph.",
    ],
)
def test_an_em_dash_in_an_answer_prose_line_passes(text: str) -> None:
    assert check_text(text).passed


def test_all_three_rules_are_reported_in_order() -> None:
    verdict = check_text(f"Passionate. {words(90)}\n- A \u2014 b")

    assert rules(verdict) == [ToneRule.BANNED_PHRASE, ToneRule.SENTENCE_LENGTH, ToneRule.EM_DASH]
    assert verdict.rule_counts() == {"banned_phrase": 1, "sentence_length": 1, "em_dash": 1}


def test_a_violation_is_frozen_and_round_trips() -> None:
    violation = ToneViolation(rule=ToneRule.EM_DASH, phrase="A \u2014 b", detail="x")

    assert ToneViolation.model_validate_json(violation.model_dump_json()) == violation
    with pytest.raises(ValueError, match="frozen"):
        violation.phrase = "other"  # type: ignore[misc]


def test_the_tone_version_is_set() -> None:
    assert TONE_VERSION


# ----------------------------------------------------------------- two separate contracts


def test_the_gate_imports_nothing_from_the_frontend() -> None:
    source = Path(tone.__file__).read_text(encoding="utf-8")
    imported = [
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    ]

    assert all(name is not None and not name.startswith("frontend") for name in imported)
    assert re.search(r"^\s*(?:from|import)\s+\S*denylist", source, re.MULTILINE) is None


def test_the_frontend_denylist_does_not_reference_the_gate() -> None:
    source = FRONTEND_DENYLIST.read_text(encoding="utf-8")

    assert "domain/tone" not in source and "tone.py" not in source
    assert "propulse" not in source
    assert re.search(r"^\s*import\b.*tone", source, re.MULTILINE) is None


# ------------------------------------------------------------------ review follow-ups (3.5)


@pytest.mark.parametrize(
    ("text", "phrase"),
    [
        ("Des ingénieurs passionnés.", "passionnés"),
        ("Des équipes passionnées.", "passionnées"),
        ("Je suis ravi d'intégrer votre équipe.", "je suis ravi d'"),
        (
            "Je suis ravie d\N{RIGHT SINGLE QUOTATION MARK}intégrer votre équipe.",
            "je suis ravie d'",
        ),
    ],
)
def test_french_inflections_and_elisions_are_banned(text: str, phrase: str) -> None:
    assert phrase in [v.phrase for v in check_text(text).violations]


def test_je_suis_ravi_de_is_not_the_elided_phrase() -> None:
    phrases = [v.phrase for v in check_text("Je suis ravi de postuler.").violations]

    assert phrases == ["je suis ravi de"]


@pytest.mark.parametrize(
    "end",
    [
        '."',
        ".'",
        ".)",
        ".]",
        ".\N{RIGHT DOUBLE QUOTATION MARK}",
        ".\N{RIGHT SINGLE QUOTATION MARK}",
        "\N{HORIZONTAL ELLIPSIS}",
        "!\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}",
    ],
)
def test_a_sentence_ends_before_closing_quotes_and_brackets(end: str) -> None:
    assert check_text(f"{words(20)}{end} {words(20)}{end}").passed
    assert not check_text(f"{words(20)}, {words(20)}{end}").passed  # one sentence of 40


def test_a_french_quotation_ends_its_sentence() -> None:
    text = (
        f"Il a dit \N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}{words(20)}."
        f"\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK} {words(20)}."
    )

    assert check_text(text).passed


@pytest.mark.parametrize(
    "line",
    [
        "-5% \N{EM DASH} of the budget.",
        "**Note** \N{EM DASH} this is prose.",
        "\N{BULLET}x \N{EM DASH} y",
    ],
)
def test_a_marker_without_whitespace_starts_prose(line: str) -> None:
    assert check_text(line).passed


def test_a_marker_followed_by_whitespace_is_a_bullet() -> None:
    assert not check_text("* Led a team \N{EM DASH} 5 people").passed
