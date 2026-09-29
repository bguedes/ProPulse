"""The Offer's matched keywords, surfaced in the adapted CV's opening (FR-4, story 3.6).

The **keywords** of an adaptation (decision 4) are the first :data:`MAX_KEYWORDS` of the
Offer's current Score ``matched``, in order, that the canonical CV holds in its **opening**: the
summary, or the first experience entry's role, bullets and technologies. They are filtered
first, then taken five. A keyword the CV holds only elsewhere (an older entry, education, the
headline) is never required: surfacing it in the opening would misattribute it, and one absent
from the CV would be a fabrication. When the canonical CV is detected in another language than
the target (a translated adaptation), only the required keywords that are technologies of the
first entry stay required: a translated sentence need not keep a keyword's words.

Matching is deterministic: both sides are normalised by
:func:`propulse.domain.cv_fidelity.normalise` (NFKC, casefold, dashes and quotes unified), and a
keyword matches on word boundaries (``RAG`` is not in ``leverage``), its inner spaces matching
any whitespace. A boundary is only required where the keyword starts or ends with a word
character, so ``C++`` or ``.NET`` still match. A keyword of at most
:data:`SHORT_KEYWORD` characters (``Go``, ``R``, ``C``) matches case-sensitively on the NFKC
text instead, so ``go`` or ``c'est`` never hold it.

:func:`prepare` reorders the CV before the adapter sees it: within each experience entry, the
bullets and technologies holding a keyword come first, and so do the summary sentences, each
partition stable. Entries, education and certifications keep their order: a CV stays
reverse-chronological. No keyword is ever added by code.

:func:`missing_in_opening` is the keyword gate: every keyword must occur in the adapted CV's
opening sections, the summary plus the first experience entry (its role, bullets and
technologies). A missing keyword flags the CV; it does not block it.
"""

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache
from typing import Final

from propulse.domain.cv import CvDocument, ExperienceEntry
from propulse.domain.cv_fidelity import normalise
from propulse.domain.language import cv_texts, detect
from propulse.domain.offers import TargetLanguage

KEYWORDS_VERSION: Final = "keywords-1"
"""Folded into the adapter's configuration version; bump it when a rule here changes."""

MAX_KEYWORDS: Final = 5
SHORT_KEYWORD: Final = 2
"""A keyword this short or shorter matches case-sensitively, on the NFKC text."""


def _is_short(keyword: str) -> bool:
    return 0 < len(unicodedata.normalize("NFKC", keyword).strip()) <= SHORT_KEYWORD


def _fold(text: str, *, short: bool) -> str:
    """``text`` as matched: NFKC only for a short keyword, :func:`normalise` otherwise."""
    return unicodedata.normalize("NFKC", text) if short else normalise(text)


@lru_cache(maxsize=256)
def _pattern(keyword: str) -> re.Pattern[str] | None:
    """The word-boundary pattern of ``keyword``, folded; ``None`` for an empty keyword."""
    normalised = _fold(keyword, short=_is_short(keyword)).strip()
    if not normalised:
        return None
    body = r"\s+".join(re.escape(word) for word in normalised.split())
    start = r"(?<!\w)" if re.match(r"\w", normalised[0]) else ""
    end = r"(?!\w)" if re.match(r"\w", normalised[-1]) else ""
    return re.compile(start + body + end)


def occurs(keyword: str, texts: Iterable[str]) -> bool:
    """Whether ``keyword`` occurs in any of ``texts``, normalised, on word boundaries.

    Args:
        keyword: The keyword.
        texts: The texts searched.

    Returns:
        ``False`` for an empty keyword.
    """
    pattern = _pattern(keyword)
    if pattern is None:
        return False
    short = _is_short(keyword)
    return any(pattern.search(_fold(text, short=short)) for text in texts)


def required_keywords(
    matched: Iterable[str], cv: CvDocument, target: TargetLanguage
) -> tuple[str, ...]:
    """The keywords an adaptation must surface: the first five matched the CV's opening holds.

    Args:
        matched: The Offer's current Score ``matched``, in the Scorer's order.
        cv: The canonical CV.
        target: The Offer's ``target_language``.

    Returns:
        The first :data:`MAX_KEYWORDS` of ``matched`` occurring in the CV's opening sections,
        in order, a keyword repeated (once normalised) kept once; when the CV is detected in
        another language than ``target``, only those among the first entry's technologies.
    """
    opening = opening_texts(cv)
    held: list[str] = []
    seen: set[str] = set()
    for keyword in matched:
        key = normalise(keyword)
        if key in seen or not occurs(keyword, opening):
            continue
        seen.add(key)
        held.append(keyword)
    kept = tuple(held[:MAX_KEYWORDS])
    detected = detect(cv_texts(cv))
    if detected is None or detected == target:
        return kept
    technologies = tuple(tech for entry in cv.experience[:1] for tech in entry.technologies)
    return tuple(keyword for keyword in kept if occurs(keyword, technologies))


def _first(items: tuple[str, ...], keywords: tuple[str, ...]) -> tuple[str, ...]:
    """``items`` with those holding a keyword first; each partition keeps its order."""
    holding = tuple(item for item in items if any(occurs(word, (item,)) for word in keywords))
    return (*holding, *(item for item in items if item not in holding))


def _prepared_entry(entry: ExperienceEntry, keywords: tuple[str, ...]) -> ExperienceEntry:
    return entry.model_copy(
        update={
            "bullets": _first(entry.bullets, keywords),
            "technologies": _first(entry.technologies, keywords),
        }
    )


def prepare(cv: CvDocument, keywords: Iterable[str]) -> CvDocument:
    """``cv`` with the lines carrying a keyword moved first, before the adapter sees it.

    Args:
        cv: The canonical CV.
        keywords: The required keywords.

    Returns:
        A new document: within each experience entry, bullets and technologies holding a keyword
        first; summary sentences likewise; everything else, the entries' order included,
        unchanged. ``cv`` itself is left as it is.
    """
    words = tuple(keywords)
    if not words:
        return cv
    return cv.model_copy(
        update={
            "summary": _first(cv.summary, words),
            "experience": tuple(_prepared_entry(entry, words) for entry in cv.experience),
        }
    )


def opening_texts(cv: CvDocument) -> tuple[str, ...]:
    """The opening sections' texts: the summary, then the first entry's role, bullets, tools."""
    first = cv.experience[:1]
    return (
        *cv.summary,
        *(text for entry in first for text in (entry.role, *entry.bullets, *entry.technologies)),
    )


def missing_in_opening(cv: CvDocument, keywords: Iterable[str]) -> tuple[str, ...]:
    """The keyword gate: each keyword absent from ``cv``'s opening sections.

    Args:
        cv: The adapted CV.
        keywords: The required keywords.

    Returns:
        The missing keywords, in order; empty when the gate passes.
    """
    opening = opening_texts(cv)
    return tuple(keyword for keyword in keywords if not occurs(keyword, opening))
