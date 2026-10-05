"""Digest chrome: the lines of a job-alert digest's own layout, never an Offer (quick fix QF-1).

A digest's header (``Votre alerte Emploi pour …``, ``Élargissez votre recherche``), a section
heading (``Offres d’emploi Nuage``, ``Recommandations basées sur votre activité``), a section
footer (``Voir toutes les offres d’emploi…``), the saved-job reminder lines, and a counted header
(``Plus de 30 nouvelles offres d’emploi correspondent …``, ``30 new jobs match …``) are the
digest's chrome. The LinkedIn digest parser drops such lines before it counts a card's fields;
the discover stage refuses a card with a chrome title or company, whatever parser produced it;
a manual add whose title and company are both chrome is refused; and the boot sweep hides the
stored Offers whose title and company are both chrome.

A line is compared once normalised (:func:`normalise`): NFKC (a no-break space is a space),
``’``, ``‘`` and ``ʼ`` read as ``'``, casefolded, accents dropped, whitespace collapsed and
stripped. It is chrome only when one of :data:`CHROME_LINES` matches the **whole** normalised
line: a known phrase on its own (an optional final period allowed), or a known opening followed
by a word boundary and the text such a line carries (``Votre alerte Emploi pour <search>``,
``Offres d’emploi <facet>`` for the facets LinkedIn uses). ``Jobs for Youth``, ``Jobs For You
SAS`` or ``Offres d’emploi chez X`` are therefore never chrome.
"""

import re
import unicodedata
from enum import StrEnum
from typing import Final

_APOSTROPHES: Final = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})
_SPACES: Final = re.compile(r"\s+")
_FACETS: Final = r"(?:nuage|cloud|hybrides?|a distance|teletravail|sur site|entreprise)"
_COUNT: Final = r"(?:plus de |more than )?\d[\d .,]*"
_FOOTER_TAIL: Final = r"(?: (?:sur|on) linkedin)? ?:? ?(?:https?://.*)?"
"""What may follow a section footer: where, a colon, and its link (with any text after it)."""
CHROME_LINES: Final = tuple(
    re.compile(pattern)
    for pattern in (
        # the header, and the line under it
        r"votre alerte(?: d'emploi| emploi)?\.?",
        r"votre alerte (?:d'emploi |emploi )?pour \S.*",
        r"your job alert for \S.*",
        r"de nouvelles offres d'emploi correspondent\b.*",
        r"new jobs match your preferences\.?",
        # the recommendation digest's header and section headings
        r"elargissez votre recherche\.?",
        r"recommandations basees sur votre activite\.?",
        r"recommendations based on your (?:activity|profile)\.?",
        rf"offres d'emploi {_FACETS}",
        r"offres d'emploi similaires a \S.*",
        r"jobs similar to \S.*",
        r"jobs for you\.?",
        r"recommended for you\.?",
        # a section footer
        rf"voir toutes les offres(?: d'emploi)?(?: enregistrees)?{_FOOTER_TAIL}",
        rf"see all(?: saved)? jobs{_FOOTER_TAIL}",
        # the saved-job reminder
        r"votre offre d'emploi enregistree chez \S.*",
        r"vos autres offres d'emploi enregistrees\.?",
        r"your saved job at \S.*",
        r"your other saved jobs\.?",
        # a counted header
        rf"{_COUNT} ?nouvelles? offres? d'emploi correspond(?:ent)?\b.*",
        rf"{_COUNT} ?new jobs? match(?:es)?\b.*",
    )
)
"""Each matches a whole normalised chrome line, and nothing else."""


class ChromeMatch(StrEnum):
    """How much of an Offer's title and company is digest chrome."""

    NONE = "none"
    PARTIAL = "partial"
    """Exactly one of the two is chrome: possibly a real Offer, never dropped silently."""
    FULL = "full"
    """Both are chrome: a line of the digest's layout, not an Offer."""


def normalise(line: str) -> str:
    """``line`` as chrome is compared.

    Args:
        line: Any text.

    Returns:
        The text in NFKC, every apostrophe as ``'``, casefolded, decomposed with its combining
        marks dropped, its whitespace collapsed to one space and stripped.
    """
    folded = unicodedata.normalize("NFKC", line).translate(_APOSTROPHES).casefold()
    bare = "".join(
        char
        for char in unicodedata.normalize("NFKD", folded)
        if not unicodedata.category(char).startswith("M")
    )
    return _SPACES.sub(" ", bare).strip()


def is_chrome_line(line: str) -> bool:
    """Whether the whole of ``line`` is a line of a digest's own layout."""
    folded = normalise(line)
    return bool(folded) and any(pattern.fullmatch(folded) for pattern in CHROME_LINES)


def chrome_match(title: str, company: str) -> ChromeMatch:
    """Whether none, one or both of an Offer's ``title`` and ``company`` are chrome."""
    found = is_chrome_line(title) + is_chrome_line(company)
    return (ChromeMatch.NONE, ChromeMatch.PARTIAL, ChromeMatch.FULL)[found]
