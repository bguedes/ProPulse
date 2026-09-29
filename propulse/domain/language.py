"""The deterministic language check of an adapted CV (AD-31, story 3.6): no model involved.

:func:`detect` counts English and French function words (articles, prepositions, pronouns,
conjunctions and auxiliaries, which a technology's name or a proper name rarely is) over the texts,
normalised by :func:`propulse.domain.cv_fidelity.normalise`. A French elision (``l'``, ``d'``,
``qu'``…) followed by a letter counts as a French hit. Words both languages share
(:data:`HOMOGRAPHS`: ``a``, ``an``, ``on``, ``but``, ``par``…) are in neither list. A language wins
with at least :data:`MIN_HITS` hits and at least twice the other's count; otherwise the text is
undetermined and passes, so three short bullets never fail the check, and French prose naming
English technologies stays French.

:func:`check_cv` (decision 5) detects each section on its own: the summary sentences, then each
experience entry's bullets (the rest is names, titles and dates). Any determined section in
another language than the target is a mismatch, named by the first such section's language, so
a French summary over English bullets blocks.
"""

import re
from collections.abc import Iterable
from typing import Final, Literal

from propulse.domain.cv import CvDocument
from propulse.domain.cv_fidelity import normalise

type TargetLanguage = Literal["en", "fr"]
"""An Offer's ``target_language``, as ``propulse.domain.offers`` names it; not imported from there,
so the answers domain, which that module imports, can run this check."""

LANGUAGE_VERSION: Final = "language-1"
"""Folded into the adapter's configuration version; bump it when a list or a rule changes."""

MIN_HITS: Final = 8
DOMINANCE: Final = 2

ENGLISH_WORDS: Final = frozenset(
    {
        "the", "and", "of", "to", "with", "for", "in", "is", "are", "was", "were", "by",
        "from", "this", "that", "these", "those", "at", "it", "its", "which", "who",
        "have", "has", "had", "been", "be", "our", "their", "we", "into", "across", "through",
        "while", "not", "also", "than", "such", "each", "over", "both", "within",
        "using", "will", "can", "my", "they", "them", "then", "when", "where", "how", "what",
        "about", "between", "under", "after", "before", "since", "during", "without", "being",
    }
)  # fmt: skip
FRENCH_WORDS: Final = frozenset(
    {
        "le", "la", "les", "un", "une", "des", "du", "de", "et", "au", "aux", "dans", "pour",
        "sur", "avec", "qui", "que", "est", "sont", "été", "ce", "cet", "cette", "ces",
        "leur", "leurs", "nous", "vous", "je", "il", "elle", "ils", "elles", "mais", "ou", "où",
        "ses", "mes", "mon", "ma", "notre", "nos", "votre", "vos", "très", "chez",
        "entre", "depuis", "sous", "vers", "afin", "lors", "selon", "ainsi", "aussi",
        "dont", "être", "avoir", "était", "ont", "auprès", "notamment", "également", "puis",
    }
)  # fmt: skip
HOMOGRAPHS: Final = frozenset(
    {"a", "an", "as", "or", "but", "on", "plus", "en", "par", "sans", "sa", "son", "i", "fin"}
)
"""Frequent words in both languages (``an`` is a French year, ``but`` a French goal): no hit."""
_TOKEN: Final = re.compile(r"[^\W\d_]+")
_ELISION: Final = re.compile(r"(?<!\w)(?:l|d|qu|j|n|s|c|m|t|jusqu|lorsqu|puisqu)'(?=[^\W\d_])")


def counts(texts: Iterable[str]) -> tuple[int, int]:
    """The English and French hits over ``texts``.

    Args:
        texts: The texts.

    Returns:
        ``(english, french)``: function-word occurrences, French elisions counted as French.
    """
    english = french = 0
    for text in texts:
        normalised = normalise(text)
        french += len(_ELISION.findall(normalised))
        for token in _TOKEN.findall(normalised):
            english += token in ENGLISH_WORDS
            french += token in FRENCH_WORDS
    return english, french


def detect(texts: Iterable[str]) -> TargetLanguage | None:
    """The language ``texts`` are written in, or ``None`` when undetermined.

    Args:
        texts: The texts.

    Returns:
        ``en`` or ``fr`` when that language has at least :data:`MIN_HITS` hits and at least
        :data:`DOMINANCE` times the other's; ``None`` otherwise.
    """
    english, french = counts(texts)
    if english >= MIN_HITS and english >= DOMINANCE * french:
        return "en"
    if french >= MIN_HITS and french >= DOMINANCE * english:
        return "fr"
    return None


def cv_texts(cv: CvDocument) -> tuple[str, ...]:
    """The texts the check reads: the summary sentences, then every bullet."""
    return (*cv.summary, *(bullet for entry in cv.experience for bullet in entry.bullets))


def check_cv(cv: CvDocument, target: TargetLanguage) -> TargetLanguage | None:
    """The language gate: the language of the first determined section that is not ``target``.

    Args:
        cv: The adapted CV.
        target: The Offer's ``target_language``.

    Returns:
        The mismatching detected language; ``None`` when every section is in ``target`` or
        undetermined.
    """
    for section in cv_sections(cv):
        detected = detect(section)
        if detected is not None and detected != target:
            return detected
    return None


def cv_sections(cv: CvDocument) -> tuple[tuple[str, ...], ...]:
    """The sections the gate detects on their own: the summary, then each entry's bullets."""
    return (cv.summary, *(entry.bullets for entry in cv.experience))
