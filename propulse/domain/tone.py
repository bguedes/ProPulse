"""The recruiter-facing tone gate (FR-5 tone contract, AD-26): three rules, checked exactly.

The PRD's three mechanical rules are checked here deterministically, with no model call:

- **Banned phrases.** :data:`BANNED_PHRASES` (the PRD's English list plus its French
  equivalents), matched case-insensitively on text normalised by
  :func:`propulse.domain.cv_fidelity.normalise`, on word boundaries (``compassionate`` does
  not hold ``passionate``), a phrase's inner spaces matching any whitespace. Every phrase is
  checked whatever the target language. A phrase ending in an elision (``je suis ravi d'``)
  matches whatever word follows it, and a curly apostrophe matches a straight one.
- **Sentence length.** The mean number of words per sentence over all checked text is at most
  :data:`MAX_MEAN_WORDS`. Sentences end on ``.``, ``!``, ``?`` or ``…``, optionally followed
  by closing quotes or brackets (``"``, ``'``, ``’``, ``”``, ``)``, ``]``, ``»``), then by
  whitespace or the end; each bullet (and each paragraph or CV summary item) ends one. A word
  is a whitespace-separated token holding a letter or a digit. An empty text passes. Known
  limitation: an abbreviation followed by a space (``e.g. ``, ``M. ``) ends a sentence too,
  which can only lower the mean.
- **No em-dash inside a bullet.** U+2014 or U+2015 inside a CV bullet, or inside an answer's
  line starting with ``-``, ``*`` or ``•`` followed by whitespace, or with a number followed
  by ``.`` or ``)`` and whitespace (so ``-5%`` or ``**Note**`` starts prose). An em-dash in
  prose passes this rule.

:func:`check_cv` reads a CV's summary sentences and bullets only: the header, employers, roles,
technologies, periods and credentials are Bruno's own words or proper names.
:func:`check_text` reads any other recruiter-facing text, such as a drafted answer (story 3.8).
:func:`sentences` splits such a text into the sentences this gate counts, for the answers' claim
check.

This gate and the app's microcopy denylist (``frontend/src/copy/denylist.ts``) are separate
contracts: neither imports the other.
"""

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvDocument
from propulse.domain.cv_fidelity import normalise

TONE_VERSION: Final = "tone-1"
"""Folded into every configuration version that gates on tone; bump it when a rule changes."""

MAX_MEAN_WORDS: Final = 25
BANNED_PHRASES: Final[tuple[str, ...]] = (
    # The PRD's list (FR-5 tone contract).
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
    # Their French equivalents (Bruno, 2026-09-29).
    "passionné",
    "passionnée",
    "passionnés",
    "passionnées",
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
)
EM_DASHES: Final = frozenset({"\u2014", "\u2015"})
_SENTENCE_END: Final = re.compile(r"(?:[.!?]+|\u2026)+[\"'\u2019\u201d)\]\u00bb]*(?=\s|$)")
_HAS_WORD: Final = re.compile(r"[^\W_]")
_ABBREVIATION: Final = re.compile(r"(?<!\w)(?:e\.g|i\.e|etc|approx|u\.s|dr|vs)\.$", re.IGNORECASE)
"""An abbreviation :func:`sentences` never ends a sentence after; the tone gate still does."""
_BULLET_LINE: Final = re.compile(r"^\s*(?:[-*\u2022](?=\s)|\d+[.)](?=\s|$))")
_BULLET_MARKER: Final = re.compile(r"^\s*(?:[-*\u2022](?=\s)|\d+[.)](?=\s|$))\s*")


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    normalised = normalise(phrase)
    body = r"\s+".join(re.escape(word) for word in normalised.split(" "))
    start = r"(?<!\w)" if _is_word_char(normalised[0]) else ""
    end = r"(?!\w)" if _is_word_char(normalised[-1]) else ""
    return re.compile(start + body + end)


def _is_word_char(char: str) -> bool:
    return re.match(r"\w", char) is not None


_PATTERNS: Final = tuple((phrase, _phrase_pattern(phrase)) for phrase in BANNED_PHRASES)


class ToneRule(StrEnum):
    """The rule a violation breaks."""

    BANNED_PHRASE = "banned_phrase"
    SENTENCE_LENGTH = "sentence_length"
    EM_DASH = "em_dash"


class ToneViolation(BaseModel):
    """One broken rule.

    Attributes:
        rule: The rule.
        phrase: The banned phrase as the denylist lists it, the bullet holding an em-dash, or
            the mean sentence length (for example ``31.0``).
        detail: What is wrong, in words, for Bruno and for the regenerating model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: ToneRule
    phrase: str
    detail: str = ""


class ToneVerdict(BaseModel):
    """The gate's verdict on one text.

    Attributes:
        violations: Every violation, banned phrases first, then the sentence length, then each
            bullet holding an em-dash; empty when the text passes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    violations: tuple[ToneViolation, ...] = ()

    @property
    def passed(self) -> bool:
        """Whether no rule is broken."""
        return not self.violations

    def rule_counts(self) -> dict[str, int]:
        """How many violations per rule code, every rule present; never a phrase."""
        counts = Counter(violation.rule.value for violation in self.violations)
        return {rule.value: counts.get(rule.value, 0) for rule in ToneRule}


def check_cv(doc: CvDocument) -> ToneVerdict:
    """Check a CV's summary sentences and bullets against the three rules.

    Args:
        doc: The CV.

    Returns:
        The verdict; the em-dash rule reads the bullets only.
    """
    bullets = tuple(bullet for item in doc.experience for bullet in item.bullets)
    return _verdict(prose=doc.summary, bullets=bullets)


def check_text(text: str) -> ToneVerdict:
    """Check any recruiter-facing text, such as a drafted answer, against the three rules.

    Lines starting with ``-``, ``*``, ``•`` or a number followed by ``.`` or ``)`` are bullets;
    the other lines form paragraphs, a blank line or a bullet ending one.

    Args:
        text: The text.

    Returns:
        The verdict; the em-dash rule reads the bullet lines only.
    """
    prose, bullets = _split_answer(text)
    return _verdict(prose=prose, bullets=bullets)


def sentences(text: str) -> tuple[str, ...]:
    """The sentences of ``text``, in order, as the sentence-length rule counts them.

    Paragraphs and bullet lines are read as :func:`check_text` reads them; a bullet's marker is
    dropped. A sentence keeps its closing punctuation and quotes, and ends where the tone gate
    ends one (the same pattern), except after a common abbreviation (``e.g.``, ``i.e.``,
    ``etc.``, ``approx.``, ``U.S.``, ``Dr.``, ``vs.``); a stretch without a letter or a digit is
    not a sentence.

    Args:
        text: Any recruiter-facing text, such as a drafted answer.

    Returns:
        Each sentence, stripped, in document order.
    """
    found: list[str] = []
    for segment, _ in _segments(text):
        body = _BULLET_MARKER.sub("", segment)
        start = 0
        ends = (
            match.end()
            for match in _SENTENCE_END.finditer(body)
            if _ABBREVIATION.search(body[: match.end()]) is None
        )
        for end in (*ends, len(body)):
            sentence = body[start:end].strip()
            if _word_count(sentence):
                found.append(sentence)
            start = end
    return tuple(found)


def _segments(text: str) -> tuple[tuple[str, bool], ...]:
    """The paragraphs and the bullet lines of ``text``, in document order, bullets marked."""
    segments: list[tuple[str, bool]] = []
    current: list[str] = []
    for line in text.splitlines():
        if _BULLET_LINE.match(line) or not line.strip():
            if current:
                segments.append((" ".join(current), False))
                current = []
            if line.strip():
                segments.append((line.strip(), True))
            continue
        current.append(line.strip())
    if current:
        segments.append((" ".join(current), False))
    return tuple(segments)


def _split_answer(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The paragraphs and the bullet lines of ``text``, each in order."""
    segments = _segments(text)
    paragraphs = tuple(segment for segment, bullet in segments if not bullet)
    bullets = tuple(segment for segment, bullet in segments if bullet)
    return paragraphs, bullets


def _verdict(*, prose: Iterable[str], bullets: tuple[str, ...]) -> ToneVerdict:
    segments = (*prose, *bullets)
    violations = (
        *_banned(segments),
        *_sentence_length(segments),
        *_em_dashes(bullets),
    )
    return ToneVerdict(violations=violations)


def _banned(segments: Iterable[str]) -> Iterator[ToneViolation]:
    normalised = tuple(normalise(segment) for segment in segments)
    for phrase, pattern in _PATTERNS:
        if any(pattern.search(segment) for segment in normalised):
            yield ToneViolation(
                rule=ToneRule.BANNED_PHRASE,
                phrase=phrase,
                detail=f'the banned phrase "{phrase}" appears: remove or reword it',
            )


def _sentence_length(segments: Iterable[str]) -> Iterator[ToneViolation]:
    counts = [
        count
        for segment in segments
        for sentence in _SENTENCE_END.split(_BULLET_MARKER.sub("", segment))
        if (count := _word_count(sentence))
    ]
    if not counts:
        return
    mean = sum(counts) / len(counts)
    if mean > MAX_MEAN_WORDS:
        yield ToneViolation(
            rule=ToneRule.SENTENCE_LENGTH,
            phrase=f"{mean:.1f}",
            detail=(
                f"the mean sentence length is {mean:.1f} words, over the limit of "
                f"{MAX_MEAN_WORDS}: split the long sentences"
            ),
        )


def _word_count(sentence: str) -> int:
    return sum(1 for token in sentence.split() if _HAS_WORD.search(token))


def _em_dashes(bullets: Iterable[str]) -> Iterator[ToneViolation]:
    seen: set[str] = set()
    for bullet in bullets:
        if bullet in seen or not EM_DASHES.intersection(bullet):
            continue
        seen.add(bullet)
        yield ToneViolation(
            rule=ToneRule.EM_DASH,
            phrase=bullet,
            detail="an em-dash sits inside this bullet: use a comma or a period instead",
        )
