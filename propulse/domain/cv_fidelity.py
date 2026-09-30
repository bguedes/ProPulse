"""The deterministic fidelity check of a CV import: nothing the model did not copy gets in.

Every string field of a :class:`CvDocument` must be found in the source text, with a word
boundary at each edge that is a word character, once both sides are normalised the same way
(:func:`normalise`). A paraphrase is a fabrication with extra steps: it would become a canonical
claim that every later generation is gated against (AD-11).

An experience's bullets and technologies must be found inside that experience's own span of the
source: from its header (its employer and role, located in document order) to the next
experience's header. A bullet or technology moved from one position to another is unsupported.
The other fields (header, summary, the experiences' own employer, role and period, credentials,
languages) and any global list are checked against the whole source. A language level is checked
when the model gives one; a level the CV only draws as symbols or bars is left empty.
"""

import bisect
import re
import unicodedata
from collections.abc import Iterator, Sequence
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
_INVISIBLE: Final = dict.fromkeys((0x00AD, 0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF))
"""Soft hyphen, zero-width space, non-joiner and joiner, word joiner, byte-order mark: dropped."""
_TRANSLATION: Final[dict[int, str | None]] = {
    **_DASHES,
    **_SINGLE_QUOTES,
    **_DOUBLE_QUOTES,
    **_BULLETS,
    **_INVISIBLE,
}
_WHITESPACE: Final = re.compile(r"\s+")
_LINE_END_HYPHEN: Final = re.compile(r"(\w)[-­‐][ \t]*\r?\n[ \t]*(\w)")
_WORD: Final = re.compile(r"[^\W_]{3,}")
_WORD_CHAR: Final = re.compile(r"\w")
_MIN_LINE_WORDS: Final = 2
_HEADER_WINDOW: Final = 200
"""How close, in normalised characters, an entry's employer and role must be to pair up."""
_HEADER_FIELDS: Final = 2
_Span = tuple[int, int]


def normalise(text: str) -> str:
    """Normalise ``text`` for comparison.

    NFKC, casefold, every dash unified to ``-``, curly and angled quotes unified to ``'`` and
    ``"``, bullet glyphs dropped, invisible characters (soft hyphen, zero-width characters,
    word joiner, byte-order mark) removed, and whitespace collapsed to single spaces and
    trimmed.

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
        language's name and level.
    """
    yield from (value for value, _ in _scoped_fields(doc))


def find_unsupported(doc: CvDocument, source_text: str) -> list[str]:
    """Return every field of ``doc`` that the normalised ``source_text`` does not hold.

    A field is found when it occurs with a word boundary at each edge that is a word character:
    ``Java`` is not found in ``JavaScript``, while ``C++``, ``C#`` and ``.NET`` are found as
    written. An experience's bullets and technologies must occur inside its own span.

    Args:
        doc: The document the model produced.
        source_text: The text extracted from the source file.

    Returns:
        The offending strings, as the model wrote them, in document order and without
        duplicates; empty when the document is faithful. An empty field is always supported.
    """
    sources = tuple(
        normalise(text)
        for text in (
            source_text,
            dehyphenate(source_text),
            dehyphenate(source_text, keep_hyphen=True),
        )
    )
    spans = tuple(_entry_spans(doc, source) for source in sources)
    unsupported: list[str] = []
    for value, entry in _scoped_fields(doc):
        needle = normalise(value)
        if not needle or value in unsupported:
            continue
        pattern = _pattern(needle)
        if not any(
            pattern.search(source, *((0, len(source)) if entry is None else entry_spans[entry]))
            for source, entry_spans in zip(sources, spans, strict=True)
        ):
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


def _scoped_fields(doc: CvDocument) -> Iterator[tuple[str, int | None]]:
    """Every checked field, with the experience it is scoped to (None: the whole source)."""
    header = doc.header
    for value in (header.name, header.headline, header.location_text, *header.contacts):
        yield value, None
    for value in doc.summary:
        yield value, None
    for index, item in enumerate(doc.experience):
        for value in (item.employer, item.role, item.period_text):
            yield value, None
        for value in (*item.technologies, *item.bullets):
            yield value, index
    for credential in (*doc.education, *doc.certifications):
        for value in (credential.title, credential.issuer, credential.period_text):
            yield value, None
    for language in doc.languages:
        yield language.name, None
        yield language.level, None


def _pattern(needle: str) -> re.Pattern[str]:
    """``needle`` literally, with a word boundary at each edge that is a word character."""
    head = r"(?<!\w)" if _WORD_CHAR.match(needle[0]) else ""
    tail = r"(?!\w)" if _WORD_CHAR.match(needle[-1]) else ""
    return re.compile(head + re.escape(needle) + tail)


def _entry_spans(doc: CvDocument, source: str) -> list[_Span]:
    """Each experience's span of the normalised source: from its header to the next header.

    Headers are located in document order, each after the previous one, so a repeated employer
    or role anchors to its own entry; an entry out of the source's order is located from the
    start. An entry whose header is not found at all (both fields empty or not in the source,
    which the check reports anyway) spans the whole source.
    """
    starts: list[int | None] = []
    cursor = 0
    for item in doc.experience:
        needles = (normalise(item.employer), normalise(item.role))
        patterns = [_pattern(needle) for needle in needles if needle]
        start = _header_start(patterns, source, cursor)
        if start is None and cursor:
            start = _header_start(patterns, source, 0)
        starts.append(start)
        if start is not None:
            cursor = start + 1
    located = sorted({start for start in starts if start is not None})
    spans: list[_Span] = []
    for start in starts:
        if start is None:
            spans.append((0, len(source)))
            continue
        after = bisect.bisect_right(located, start)
        spans.append((start, located[after] if after < len(located) else len(source)))
    return spans


def _header_start(patterns: Sequence[re.Pattern[str]], source: str, origin: int) -> int | None:
    """Where an entry's header starts at or after ``origin``.

    The first employer with the role close by; else the first of either one.
    """
    if len(patterns) == _HEADER_FIELDS:
        employer, role = patterns
        for match in employer.finditer(source, origin):
            low = max(origin, match.start() - _HEADER_WINDOW)
            near = role.search(source, low, match.end() + _HEADER_WINDOW)
            if near is not None:
                return min(match.start(), near.start())
    starts = [found.start() for pattern in patterns if (found := pattern.search(source, origin))]
    return min(starts, default=None)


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
