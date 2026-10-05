"""Whether an Offer carries enough text to be scored (quick fix QF-2, FR-2).

A LinkedIn digest card gives a title, a company and a location, and its snippet is those three
joined: the model would judge a title and guess a number. :func:`scorable_text` is what is left
to judge once the title, the company and the location are taken out; an Offer whose
description is absent and whose snippet leaves fewer than :data:`MIN_SCORABLE_CHARS` such
characters has ``insufficient_text``.

The rule is pure and derived on every read, never stored: the Scorer stage skips the model on
it, the scoring sweep does not queue it, resolution treats it as eligible whatever an older
Score says, and the morning list shows "texte insuffisant" in place of a stale numeral. A
stored Score is never deleted; the rule simply takes precedence over it.

An Offer with a description (pasted, driven, or read from the employer's page) is always
scorable: a hydration must lead to a real Score, whatever the length of the text it brought.
"""

import json
import re
import unicodedata
from typing import Final, Protocol

from propulse.domain.hashing import short_hash

MIN_SCORABLE_CHARS: Final = 200
"""The scorable floor, in characters of :func:`scorable_text`.

The measure is the snippet once the title, the company and the location are removed
(case-insensitively, after NFC normalisation), with the separators and punctuation left between
them dropped and whitespace collapsed to one space. A LinkedIn digest card measures 0 by
construction (its snippet is exactly those three fields joined by ``" · "``); the snippet
itself is capped at 280 characters (:data:`propulse.domain.offers.SNIPPET_LENGTH`), so a floor of
200 asks for most of a snippet to be real text about the job. A full posting runs to thousands
of characters, so it is never near the floor.
"""
INSUFFICIENT_TEXT: Final = "insufficient_text"
"""The reason a thin Offer is not scored; the Scorer's ``skipped`` result and audit carry it."""

_WHITESPACE: Final = re.compile(r"\s+")


class ScorableText(Protocol):
    """The fields the rule reads; an :class:`propulse.domain.offers.Offer` provides them."""

    @property
    def title(self) -> str:
        """The job title."""
        ...

    @property
    def company(self) -> str:
        """The hiring company."""
        ...

    @property
    def location(self) -> str | None:
        """The location, when stated."""
        ...

    @property
    def snippet(self) -> str:
        """The short excerpt the source gave."""
        ...

    @property
    def description(self) -> str | None:
        """The full text, when known."""
        ...


def _present(text: str | None) -> bool:
    return text is not None and text.strip() != ""


def _collapse(text: str) -> str:
    """NFC, whitespace collapsed to one space, stripped: how a snippet is stored."""
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()


def _whole(part: str) -> re.Pattern[str]:
    """``part`` as a whole: not preceded nor followed by a word character (Unicode-aware)."""
    return re.compile(rf"(?<!\w){re.escape(part)}(?!\w)", flags=re.IGNORECASE)


def _is_filler(char: str) -> bool:
    """Punctuation, symbols and separators: what joins removed fields, not text about the job."""
    return unicodedata.category(char)[0] in {"P", "S", "Z"}


def scorable_text(
    *,
    title: str,
    company: str,
    location: str | None,
    snippet: str,
    description: str | None,
) -> str:
    """The text there is to judge: the description if present, else the snippet's own text.

    Args:
        title: The job title.
        company: The hiring company.
        location: The location, or ``None``.
        snippet: The source's excerpt.
        description: The full text, or ``None``.

    Returns:
        The description, whitespace collapsed, when it is present; otherwise the snippet with
        every whole occurrence of the title, the company and the location removed
        (case-insensitively, never inside a word: "EY" leaves "they" and "key" alone), the
        punctuation and symbols left at the edges or alone between
        words dropped, and whitespace collapsed.
    """
    if description is not None and _present(description):
        return _collapse(description)
    text = _collapse(snippet)
    fields = sorted(
        (_collapse(part) for part in (title, company, location or "")),
        key=len,
        reverse=True,  # the longest first, so a company inside a title goes with the title
    )
    for part in fields:
        if part:
            text = _whole(part).sub(" ", text)
    words = [word for word in _WHITESPACE.split(text) if not all(map(_is_filler, word))]
    return " ".join(words)


def scorable_length(offer: ScorableText) -> int:
    """How many characters of :func:`scorable_text` ``offer`` carries."""
    return len(
        scorable_text(
            title=offer.title,
            company=offer.company,
            location=offer.location,
            snippet=offer.snippet,
            description=offer.description,
        )
    )


def text_is_insufficient(
    *,
    title: str,
    company: str,
    location: str | None,
    snippet: str,
    description: str | None,
) -> bool:
    """Whether these fields hold no description and too little snippet text to be scored.

    Returns:
        ``True`` when ``description`` is absent or blank and :func:`scorable_text` is shorter
        than :data:`MIN_SCORABLE_CHARS`.
    """
    if _present(description):
        return False
    text = scorable_text(
        title=title, company=company, location=location, snippet=snippet, description=None
    )
    return len(text) < MIN_SCORABLE_CHARS


def has_insufficient_text(offer: ScorableText) -> bool:
    """:func:`text_is_insufficient` of ``offer``'s fields."""
    return text_is_insufficient(
        title=offer.title,
        company=offer.company,
        location=offer.location,
        snippet=offer.snippet,
        description=offer.description,
    )


def text_hash_of(
    *,
    title: str,
    company: str,
    location: str | None,
    snippet: str,
    description: str | None,
) -> str:
    """The short hash of the text a Score judges; a blank description counts as none."""
    fields = {
        "title": title,
        "company": company,
        "location": location,
        "snippet": snippet,
        "description": description if _present(description) else None,
    }
    return short_hash(json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def text_hash(offer: ScorableText) -> str:
    """:func:`text_hash_of` ``offer``'s title, company, location, snippet and description.

    A Score records it (quick fix QF-2); one whose hash differs from the Offer's current text
    was made from an older text (a guess on a snippet, before a hydration) and is stale.
    """
    return text_hash_of(
        title=offer.title,
        company=offer.company,
        location=offer.location,
        snippet=offer.snippet,
        description=offer.description,
    )


def hash_matches_text(scored_text_hash: str | None, current: str, *, described: bool) -> bool:
    """Whether a Score recorded with ``scored_text_hash`` judged the text hashed ``current``.

    A Score stored before quick fix QF-2 has no hash: it is taken as current only while the
    Offer has no description (``described`` false), since a description can only have come
    with a hydration, or the Score was made from it, and one new run then records its hash.
    """
    if scored_text_hash is None:
        return not described
    return scored_text_hash == current


def score_matches_text(offer: ScorableText, scored_text_hash: str | None) -> bool:
    """:func:`hash_matches_text` against ``offer``'s current text."""
    return hash_matches_text(
        scored_text_hash, text_hash(offer), described=_present(offer.description)
    )
