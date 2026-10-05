"""A clear match confirms itself (story 9.3, ADR-0010 as amended 2026-10-05).

:func:`clear_match` is the one rule that lets a resolution confirm a found posting
automatically, with actor ``system``. All of these must hold:

- the top candidate's similarity is at or above :attr:`ClearMatchRule.similarity`, compared
  exactly, like the resolution floor (:func:`~propulse.domain.resolution.exact_similarity`,
  never the per-mille value stored);
- the two titles name the same job: they differ in no seniority, contract or level marker
  (:data:`VETO_WORDS`, ``part-time``/``temps partiel``, and any arabic or roman level number),
  compared on the raw title words, before stopwords and short words are dropped. The ranking
  is unchanged: a vetoed posting is still proposed, it only never confirms itself;
- the two locations are known and compatible (:func:`location_verdict`): a remote location on
  one side and a place on the other is unknown, and two remote ones agree only when their
  region qualifiers agree;
- the runner-up, if any, is at least :attr:`ClearMatchRule.margin` below, compared exactly;
- the top candidate's posting read is ``ok`` with a description and an apply URL;
- the posting's text supports the Offer (:func:`content_support`): at least
  :data:`MIN_SNIPPET_OVERLAP` of the snippet's distinctive words (beyond its title, company and
  location) are in the description; or, for a snippet with too few distinctive words, the
  posting was published within :data:`DATE_WINDOW` of the day the Offer was first seen. Without
  either signal, nothing confirms itself, a lone candidate included.

Every other proposal waits for Bruno (story 8.4b). The verdict carries the similarity, the
margin, the location verdict, the veto and the content support, for the audit entry; never a
title nor a text. Nothing here reads a store or fetches.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum, unique
from fractions import Fraction
from typing import Final

from propulse.domain.offers import Offer
from propulse.domain.postings import PostingRead, ReadStatus
from propulse.domain.resolution import (
    PER_MILLE,
    REMOTE_MARKERS,
    STOPWORDS,
    Candidate,
    exact_similarity,
    folded_words,
    location_compatible,
    location_known,
)

DEFAULT_SIMILARITY: Final = Fraction(85, 100)
DEFAULT_MARGIN: Final = Fraction(20, 100)
MIN_SIMILARITY: Final = Fraction(70, 100)
"""The lowest similarity the setting may hold: ADR-0010 as amended, never below 0.70."""
VETO_WORDS: Final = frozenset(
    {"senior", "sr", "lead", "principal", "staff", "head", "manager"}
    | {"junior", "jr", "intern", "internship", "stage", "stagiaire"}
    | {"alternance", "alternant", "apprenti", "apprentissage"}
    | {"freelance", "contractor", "cdd", "cdi", "interim"}
)
"""Title words that tell two jobs apart: seniority, internship, apprenticeship, contract."""
PART_TIME: Final = "part_time"
PART_TIME_PHRASES: Final = (("part", "time"), ("temps", "partiel"))
ROMAN_LEVELS: Final = frozenset({"i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix"})
"""Roman level numbers; ``x`` is left out: ``H/F/X`` is a gender marker, not a level."""
LOCATION_FILLER: Final = frozenset({"hybrid", "on", "site", "onsite", "full", "fully"})
"""Words of a remote location that qualify no region."""
CONTENT_STOPWORDS: Final = frozenset(
    {"with", "our", "your", "you", "are", "will", "this", "that", "from", "have", "has"}
    | {"who", "can", "all", "its", "their", "they", "into", "about", "more", "not", "but"}
    | {"dans", "pour", "avec", "nous", "vous", "une", "sur", "par", "est", "sont", "qui"}
    | {"que", "aux", "son", "ses", "vos", "nos", "notre", "votre", "plus", "pas", "comme"}
)
MIN_WORD_LENGTH: Final = 3
MIN_SNIPPET_OVERLAP: Final = 3
"""The least distinctive snippet words a description must hold; fewer make the snippet thin."""
DATE_WINDOW: Final = timedelta(days=30)
"""How far, at most, a posting's publication day may be from the Offer's first sighting."""
DAY_LENGTH: Final = 10
RUNNER_UP_AT: Final = 1


@unique
class LocationVerdict(StrEnum):
    """What the two locations say about the match."""

    COMPATIBLE = "compatible"
    UNKNOWN = "unknown"
    """A location is missing or vague, or one is remote and the other a place."""
    DISCORDANT = "discordant"
    """Both are known and disagree: two places, or two remote regions."""


@unique
class ContentSupport(StrEnum):
    """What, beyond the titles, says the posting is the Offer's."""

    SNIPPET = "snippet"
    """Enough of the snippet's distinctive words are in the description."""
    DATE = "date"
    """The snippet is thin, and the posting was published near the Offer's first sighting."""
    MISMATCH = "snippet_mismatch"
    """The snippet has distinctive words and the description holds too few of them."""
    NONE = "none"
    """The snippet is thin and no publication day is known, or it is too far."""


@dataclass(frozen=True)
class ClearMatchRule:
    """The two thresholds, held exactly.

    Attributes:
        similarity: The least similarity of the top candidate.
        margin: The least gap between the top candidate and the runner-up.
    """

    similarity: Fraction = DEFAULT_SIMILARITY
    margin: Fraction = DEFAULT_MARGIN

    @classmethod
    def of(cls, similarity: float, margin: float) -> "ClearMatchRule":
        """The rule from two decimal settings, read as written (``0.85`` is ``17/20``)."""
        return cls(Fraction(repr(similarity)), Fraction(repr(margin)))


@dataclass(frozen=True)
class ClearMatchVerdict:
    """Whether the top candidate confirms itself, and the evidence.

    Attributes:
        clear: Every condition holds.
        similarity: The top candidate's exact similarity, rounded per mille; 0 without one.
        margin: The gap to the runner-up, rounded per mille; ``None`` without a runner-up.
        location: The location verdict.
        read_ok: The top candidate's read is ``ok`` with a description and an apply URL.
        vetoed: The titles differ in a seniority, contract or level marker.
        support: What the posting's text says of the Offer.
    """

    clear: bool
    similarity: int
    margin: int | None
    location: LocationVerdict
    read_ok: bool
    vetoed: bool = False
    support: ContentSupport = ContentSupport.NONE


def title_markers(title: str) -> frozenset[str]:
    """The seniority, contract and level markers of ``title``, on its raw folded words."""
    words = folded_words(title)
    found = {word for word in words if word in VETO_WORDS}
    found |= {word for word in words if word.isdigit() or word in ROMAN_LEVELS}
    pairs = set(zip(words, words[1:], strict=False))
    if any(phrase in pairs for phrase in PART_TIME_PHRASES):
        found.add(PART_TIME)
    return frozenset(found)


def _remote_parts(location: str) -> tuple[bool, frozenset[str]]:
    """Whether a location says remote, and the region words that qualify it."""
    words = folded_words(location)
    remote = any(word in REMOTE_MARKERS for word in words)
    qualifiers = frozenset(
        word
        for word in words
        if word not in REMOTE_MARKERS
        and word not in LOCATION_FILLER
        and word not in STOPWORDS
        and len(word) > 1
    )
    return remote, qualifiers


def location_verdict(offer: str | None, posting: str | None) -> LocationVerdict:
    """Both known and compatible, one unknown, or both known and discordant (see the module)."""
    if offer is None or posting is None:
        return LocationVerdict.UNKNOWN
    (left_remote, left), (right_remote, right) = _remote_parts(offer), _remote_parts(posting)
    if left_remote != right_remote:
        return LocationVerdict.UNKNOWN
    if left_remote:
        if left == right or left & right:
            return LocationVerdict.COMPATIBLE
        return LocationVerdict.UNKNOWN if not (left and right) else LocationVerdict.DISCORDANT
    if not (location_known(offer) and location_known(posting)):
        return LocationVerdict.UNKNOWN
    if not location_compatible(offer, posting):
        return LocationVerdict.DISCORDANT
    return LocationVerdict.COMPATIBLE


def _content_words(text: str | None) -> frozenset[str]:
    return frozenset(
        word
        for word in folded_words(text or "")
        if len(word) >= MIN_WORD_LENGTH
        and not word.isdigit()
        and word not in STOPWORDS
        and word not in CONTENT_STOPWORDS
    )


def _day(value: str | None) -> date | None:
    try:
        return None if value is None else date.fromisoformat(value[:DAY_LENGTH])
    except ValueError:
        return None


def content_support(offer: Offer, read: PostingRead | None) -> ContentSupport:
    """What the posting's text says of the Offer (see the module)."""
    if read is None:
        return ContentSupport.NONE
    distinctive = (
        _content_words(offer.snippet)
        - _content_words(offer.title)
        - _content_words(offer.company)
        - _content_words(offer.location)
    )
    if len(distinctive) >= MIN_SNIPPET_OVERLAP:
        found = distinctive & _content_words(read.description)
        enough = len(found) >= MIN_SNIPPET_OVERLAP
        return ContentSupport.SNIPPET if enough else ContentSupport.MISMATCH
    published, seen = _day(read.published), _day(offer.first_seen_at)
    if published is not None and seen is not None and abs(published - seen) <= DATE_WINDOW:
        return ContentSupport.DATE
    return ContentSupport.NONE


def _read_ok(read: PostingRead | None) -> bool:
    return (
        read is not None
        and read.status is ReadStatus.OK
        and bool((read.description or "").strip())
        and bool(read.apply_url)
    )


def _per_mille(value: Fraction) -> int:
    return round(value * PER_MILLE)


def clear_match(
    candidates: Iterable[Candidate],
    offer: Offer,
    read: PostingRead | None,
    rule: ClearMatchRule,
) -> ClearMatchVerdict:
    """Whether the top of ``candidates`` is clearly ``offer``'s posting (see the module).

    Args:
        candidates: One resolution attempt's candidates; the lowest rank is the top one.
        offer: The Offer: its title, location, snippet and first sighting.
        read: The top candidate's posting read, or ``None`` when it has none.
        rule: The thresholds.
    """
    ranked = sorted(candidates, key=lambda candidate: candidate.rank)
    if not ranked:
        return ClearMatchVerdict(False, 0, None, LocationVerdict.UNKNOWN, _read_ok(read))
    top = ranked[0]
    similarity = exact_similarity(offer, top.title, top.location)
    runner_up = (
        None
        if len(ranked) <= RUNNER_UP_AT
        else exact_similarity(offer, ranked[RUNNER_UP_AT].title, ranked[RUNNER_UP_AT].location)
    )
    margin = None if runner_up is None else similarity - runner_up
    location = location_verdict(offer.location, top.location)
    read_ok = _read_ok(read)
    vetoed = title_markers(offer.title) != title_markers(top.title)
    support = content_support(offer, read)
    clear = (
        similarity >= rule.similarity
        and not vetoed
        and location is LocationVerdict.COMPATIBLE
        and (margin is None or margin >= rule.margin)
        and read_ok
        and support in {ContentSupport.SNIPPET, ContentSupport.DATE}
    )
    return ClearMatchVerdict(
        clear=clear,
        similarity=_per_mille(similarity),
        margin=None if margin is None else _per_mille(margin),
        location=location,
        read_ok=read_ok,
        vetoed=vetoed,
        support=support,
    )
