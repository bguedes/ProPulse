"""The deterministic fidelity check of a CV import: nothing the model did not copy gets in.

Every string field of a :class:`CvDocument` must be a substring of the source text, once both
sides are normalised the same way (:func:`normalise`). A paraphrase is a fabrication with extra
steps: it would become a canonical claim that every later generation is gated against (AD-11).
Language levels are not checked: they are often rendered as symbols or bars in a CV.
"""

import re
import unicodedata
from collections.abc import Iterator
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvDocument

_DASHES: Final = dict.fromkeys(
    (0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212, 0xFE58, 0xFE63, 0xFF0D), "-"
)
_SINGLE_QUOTES: Final = dict.fromkeys((0x2018, 0x2019, 0x201A, 0x201B, 0x2032, 0x00B4, 0x60), "'")
_DOUBLE_QUOTES: Final = dict.fromkeys((0x201C, 0x201D, 0x201E, 0x201F, 0x2033, 0x00AB, 0x00BB), '"')
_BULLETS: Final = dict.fromkeys(
    (0x2022, 0x2023, 0x2043, 0x2219, 0x25AA, 0x25AB, 0x25CF, 0x25CB, 0x25E6, 0x25A0, 0x25A1)
    + (0x00B7, 0xF0B7, 0x27A2, 0xF0A7, 0xF0D8),
    " ",
)
_TRANSLATION: Final = {**_DASHES, **_SINGLE_QUOTES, **_DOUBLE_QUOTES, **_BULLETS}
_WHITESPACE: Final = re.compile(r"\s+")
_LINE_END_HYPHEN: Final = re.compile(r"(\w)[-­‐][ \t]*\r?\n[ \t]*(\w)")
_WORD: Final = re.compile(r"[^\W_]{3,}")
_MIN_LINE_WORDS: Final = 2


def normalise(text: str) -> str:
    """Normalise ``text`` for comparison.

    NFKC, casefold, every dash unified to ``-``, curly and angled quotes unified to ``'`` and
    ``"``, bullet glyphs dropped, and whitespace collapsed to single spaces and trimmed.

    Args:
        text: Any text.

    Returns:
        The normalised text.
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    unified = unicodedata.normalize("NFKC", folded).translate(_TRANSLATION)
    return _WHITESPACE.sub(" ", unified).strip()


def checked_fields(doc: CvDocument) -> Iterator[str]:
    """Yield every string field the fidelity check covers, in document order.

    Args:
        doc: The document.

    Yields:
        Header values, summary sentences, then per experience its employer, role, period,
        technologies and bullets, then each credential's title, issuer and period, then each
        language name.
    """
    header = doc.header
    yield from (header.name, header.headline, header.location_text, *header.contacts)
    yield from doc.summary
    for item in doc.experience:
        yield from (item.employer, item.role, item.period_text, *item.technologies, *item.bullets)
    for credential in (*doc.education, *doc.certifications):
        yield from (credential.title, credential.issuer, credential.period_text)
    for language in doc.languages:
        yield language.name


def find_unsupported(doc: CvDocument, source_text: str) -> list[str]:
    """Return every field of ``doc`` that is not a substring of ``source_text``, normalised.

    Args:
        doc: The document the model produced.
        source_text: The text extracted from the source file.

    Returns:
        The offending strings, as the model wrote them, in document order and without
        duplicates; empty when the document is faithful. An empty field is always supported.
    """
    sources = (
        normalise(source_text),
        normalise(dehyphenate(source_text)),
        normalise(dehyphenate(source_text, keep_hyphen=True)),
    )
    unsupported: list[str] = []
    for value in checked_fields(doc):
        needle = normalise(value)
        if needle and all(needle not in source for source in sources) and value not in unsupported:
            unsupported.append(value)
    return unsupported


def dehyphenate(text: str, *, keep_hyphen: bool = False) -> str:
    """Rejoin words a PDF split across lines: ``archi-`` then a line break then ``tecture``.

    Applied to the source side only. :func:`find_unsupported` accepts a field found in the
    original text or in either joined form, so a real hyphen at a line end (``long-`` then
    ``term``) still matches as ``long-term``.

    Args:
        text: Extracted source text.
        keep_hyphen: Join the two halves but keep the hyphen.

    Returns:
        The text with each hyphen-and-line-break joined.
    """
    return _LINE_END_HYPHEN.sub(r"\1-\2" if keep_hyphen else r"\1\2", text)


class SourceCoverage(BaseModel):
    """How much of the source the document accounts for; omissions pass the fidelity check.

    Attributes:
        total_lines: Non-trivial source lines: at least two words of three or more characters.
        unmatched_lines: Those whose words are mostly absent from the document's fields.
        percent: The share of non-trivial lines matched, rounded down; 100 when there are none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_lines: int
    unmatched_lines: int
    percent: int


def source_coverage(doc: CvDocument, source_text: str) -> SourceCoverage:
    """Measure which source lines the document's fields account for.

    A line is matched when at least half of its words (three or more letters or digits,
    normalised) appear among the words of the document's fields.

    Args:
        doc: The document.
        source_text: The text extracted from the source file.

    Returns:
        The counts and the percentage; no content.
    """
    known = {word for value in checked_fields(doc) for word in _words(value)}
    total = unmatched = 0
    for line in dehyphenate(source_text).splitlines():
        words = _words(line)
        if len(words) < _MIN_LINE_WORDS:
            continue
        total += 1
        if sum(word in known for word in words) * 2 < len(words):
            unmatched += 1
    percent = 100 if total == 0 else (total - unmatched) * 100 // total
    return SourceCoverage(total_lines=total, unmatched_lines=unmatched, percent=percent)


def _words(text: str) -> list[str]:
    return _WORD.findall(normalise(text))
