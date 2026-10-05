"""Resolution: which of an employer's postings a digest offer may be (ADR-0010, story 8.3b).

An offer's company names a registry employer when one of its aliases is equal to it once both
are normalised (:func:`normalise_name`: NFKC, casefold, punctuation dropped, whitespace
collapsed). Its postings are then ranked against the offer by :func:`title_similarity`, the
Jaccard index of the two titles' token sets (:func:`title_tokens`), lowered by
:data:`LOCATION_PENALTY` when :func:`location_compatible` says the two locations disagree. The
postings at or above :data:`SIMILARITY_FLOOR` are kept, best first, at most
:data:`MAX_CANDIDATES` of them (:func:`rank_candidates`).

A :class:`Candidate` is a proposal, never a fact: nothing here reads a posting or changes an
Offer's hydration (story 8.4). Similarities are held as integers per mille, the unit the store
keeps, so a ranking and its stored rows never disagree by a rounding.

Title tokens fold accents too (a title read from a URL slug has lost them) and treat
punctuation as a separator, so ``Architecte IA H/F`` and ``Architecte-IA`` share every token.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum, unique
from fractions import Fraction
from typing import Final
from uuid import UUID

from propulse.domain.careers import IndexResult, IndexStatus, PostingRef
from propulse.domain.hashing import short_hash
from propulse.domain.offers import Offer
from propulse.domain.run_keys import KEY_SEPARATOR, stage_run_key

RESOLVE_STAGE: Final = "resolve"
RESOLVE_VERSION: Final = "resolve-1"
RETRY_MARKER: Final = "retry"
RETRY_AFTER: Final = timedelta(hours=6)
"""How long an ``employer_unreachable`` attempt waits before the sweep retries it."""
"""Folded into every resolution run key; a change of the ranking rules bumps it."""
SIMILARITY_FLOOR: Final = Fraction(45, 100)
"""Compared exactly, before any rounding: 0.4496 is below it, not rounded up to 450."""
MAX_CANDIDATES: Final = 3
LOCATION_PENALTY: Final = Fraction(6, 10)
PER_MILLE: Final = 1000
FLOOR_PER_MILLE: Final = round(SIMILARITY_FLOOR * PER_MILLE)

STOPWORDS: Final = frozenset(
    {"h", "f", "m", "d", "cdi", "cdd", "the", "and", "of", "de", "des", "du", "et", "la", "le"}
    | {"les", "en", "for", "a", "an"}
)
"""Title tokens that say nothing about the role; single characters are dropped as well."""
REMOTE_MARKERS: Final = frozenset({"remote", "teletravail"})
"""Tokens that say a location is remote, accents folded (``télétravail``)."""
LOCATION_NOISE: Final = frozenset({"france", "hybrid"}) | REMOTE_MARKERS
"""Location tokens that never tell two places apart; ``on site`` is removed as a phrase."""
PARIS: Final = "paris"
PARIS_REGIONS: Final = ("ile de france", "ville de paris")
"""Phrases whose location includes Paris."""

_WHITESPACE: Final = re.compile(r"\s+")
_ON_SITE: Final = re.compile(r"\bon site\b|\bonsite\b")
_SEVERAL_LOCATIONS: Final = re.compile(r"\d+ locations?")
"""Workday's ``locationsText`` for a posting in several places: as good as unknown."""


@unique
class ResolutionStatus(StrEnum):
    """How one resolution attempt ended."""

    CANDIDATES_FOUND = "candidates_found"
    NOT_FOUND_ON_EMPLOYER_SITE = "not_found_on_employer_site"
    """No posting reached the floor: the offer stays ``snippet_only``, the paste path holds."""
    EMPLOYER_UNREACHABLE = "employer_unreachable"
    """The index was ``unreachable`` or ``unparseable`` and yielded no candidate."""


@dataclass(frozen=True)
class Candidate:
    """One posting proposed for an offer.

    Attributes:
        rank: Its place, from 1 (the best).
        title: The posting's title, as its index gave it.
        location: The posting's location, or ``None`` when the index did not give it.
        url: The posting's public URL on the employer's site.
        similarity: Its similarity to the offer, per mille, the location penalty applied.
    """

    rank: int
    title: str
    location: str | None
    url: str
    similarity: int


@dataclass(frozen=True)
class NewResolutionAttempt:
    """One attempt, before it is stored.

    Attributes:
        offer_id: The offer resolved.
        run_key: Its run key (:func:`resolution_run_key`), unique.
        input_hash: :func:`resolution_input_hash` of the offer.
        employer: The registry entry's name.
        status: How it ended.
        cause: The index's named cause, if any.
        postings_seen: How many postings the index yielded.
    """

    offer_id: UUID
    run_key: str
    input_hash: str
    employer: str
    status: ResolutionStatus
    cause: str | None
    postings_seen: int


@dataclass(frozen=True)
class ResolutionAttempt(NewResolutionAttempt):
    """A stored attempt and its candidates, best first.

    Attributes:
        created_at: When it was stored; UTC ISO-8601 with a trailing ``Z``.
        candidates: Its candidates, by rank; empty unless ``candidates_found``.
    """

    created_at: str
    candidates: tuple[Candidate, ...]


def _unaccented(text: str) -> str:
    """NFKC, casefold, then NFKD with the combining marks dropped."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        char
        for char in unicodedata.normalize("NFKD", folded)
        if not unicodedata.category(char).startswith("M")
    )


def normalise_name(text: str | None) -> str:
    """NFKC, casefold, accents folded, punctuation dropped, whitespace collapsed (aliases)."""
    bare = _unaccented(text or "")
    kept = "".join(char for char in bare if not unicodedata.category(char).startswith("P"))
    return _WHITESPACE.sub(" ", kept).strip()


def _folded_words(text: str) -> str:
    """NFKC, casefold, accents removed, punctuation and symbols as spaces, collapsed."""
    bare = _unaccented(text)
    spaced = "".join(" " if unicodedata.category(char)[0] in {"P", "S"} else char for char in bare)
    return _WHITESPACE.sub(" ", spaced).strip()


def folded_words(text: str) -> tuple[str, ...]:
    """``text``'s words, folded like a title's, before any stopword or short word is dropped."""
    return tuple(_folded_words(text).split())


def title_tokens(title: str) -> frozenset[str]:
    """A title's significant tokens: folded, without stopwords or single characters."""
    return frozenset(
        token for token in _folded_words(title).split() if len(token) > 1 and token not in STOPWORDS
    )


def _jaccard(left: str, right: str) -> Fraction:
    """The exact Jaccard index of the two titles' token sets; 0 when either has none."""
    a, b = title_tokens(left), title_tokens(right)
    if not a or not b:
        return Fraction(0)
    return Fraction(len(a & b), len(a | b))


def title_similarity(left: str, right: str) -> float:
    """The Jaccard index of the two titles' token sets; 0 when either has none."""
    return float(_jaccard(left, right))


def _place(location: str) -> tuple[frozenset[str], bool]:
    """A location's distinguishing tokens, and whether it says remote."""
    words = _folded_words(location)
    if _SEVERAL_LOCATIONS.fullmatch(words):
        return frozenset(), False
    tokens = set(_ON_SITE.sub(" ", words).split())
    remote = bool(tokens & REMOTE_MARKERS)
    if any(region in words for region in PARIS_REGIONS):
        tokens.add(PARIS)
    kept = frozenset(
        token
        for token in tokens
        if len(token) > 1 and token not in LOCATION_NOISE and token not in STOPWORDS
    )
    return kept, remote


def location_compatible(offer: str | None, posting: str | None) -> bool:
    """Whether two locations may be the same place.

    They are, unless both are known, neither says remote (or ``télétravail``), and once
    ``france``, ``hybrid``, ``remote``, ``télétravail`` and ``on site`` are removed they share
    no token (``Île-de-France`` and ``Ville de Paris`` count as ``Paris``). A location left
    with no token is unknown.
    """
    if offer is None or posting is None:
        return True
    (left, left_remote), (right, right_remote) = _place(offer), _place(posting)
    if left_remote or right_remote or not left or not right:
        return True
    return bool(left & right)


def location_known(location: str | None) -> bool:
    """Whether a location says where: given, and either remote or left with a token.

    ``France``, ``Hybrid`` or ``3 locations`` alone say nothing: such a location is unknown,
    as :func:`location_compatible` treats it.
    """
    if location is None:
        return False
    tokens, remote = _place(location)
    return remote or bool(tokens)


def exact_similarity(offer: Offer, title: str, location: str | None) -> Fraction:
    """The exact similarity of a posting titled ``title`` at ``location`` to ``offer``.

    The Jaccard index of the two titles, lowered by :data:`LOCATION_PENALTY` when the
    locations disagree; never rounded, so a threshold compares it exactly.
    """
    similarity = _jaccard(offer.title, title)
    if not location_compatible(offer.location, location):
        return similarity * LOCATION_PENALTY
    return similarity


def _similarity(offer: Offer, posting: PostingRef) -> Fraction:
    """The exact similarity, the location penalty applied."""
    return exact_similarity(offer, posting.title, posting.location)


def similarity_per_mille(offer: Offer, posting: PostingRef) -> int:
    """The posting's similarity to the offer, per mille, the location penalty applied."""
    return round(_similarity(offer, posting) * PER_MILLE)


def rank_candidates(offer: Offer, postings: Iterable[PostingRef]) -> tuple[Candidate, ...]:
    """The postings at or above the floor, best first, at most :data:`MAX_CANDIDATES`.

    Ties keep the index's order.
    """
    scored = [
        (similarity, index, posting)
        for index, posting in enumerate(postings)
        if (similarity := _similarity(offer, posting)) >= SIMILARITY_FLOOR
    ]
    best = sorted(scored, key=lambda item: (-item[0], item[1]))[:MAX_CANDIDATES]
    return tuple(
        Candidate(rank, posting.title, posting.location, posting.url, round(similarity * PER_MILLE))
        for rank, (similarity, _, posting) in enumerate(best, start=1)
    )


def resolution_outcome(
    index: IndexResult, candidates: tuple[Candidate, ...]
) -> tuple[ResolutionStatus, str | None]:
    """The attempt's status and cause, from its index and its candidates.

    A candidate wins over a failing source; without one, an ``unreachable`` or
    ``unparseable`` index is ``employer_unreachable`` and anything else
    ``not_found_on_employer_site``. The cause is the index's.
    """
    if candidates:
        return ResolutionStatus.CANDIDATES_FOUND, index.cause
    if index.status in {IndexStatus.UNREACHABLE, IndexStatus.UNPARSEABLE}:
        return ResolutionStatus.EMPLOYER_UNREACHABLE, index.cause
    return ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE, index.cause


def resolution_input_hash(offer: Offer, entry: str = "") -> str:
    """The short hash of what resolution reads: the offer and its registry entry.

    Args:
        offer: The offer: its company, title and location.
        entry: :func:`~propulse.domain.employers.entry_hash` of the matched registry entry, so
            an edited entry (an alias moved, a sitemap or a site added) resolves again.
    """
    parts = (offer.company, offer.title, offer.location or "", entry)
    return short_hash(KEY_SEPARATOR.join(parts))


def retry_run_key(base: str, previous: str) -> str:
    """The run key of a retry after an ``employer_unreachable`` attempt keyed ``previous``.

    ``short_hash(base | retry | previous)``: each retry chains on the last, so it is unique.
    """
    return short_hash(KEY_SEPARATOR.join((base, RETRY_MARKER, previous)))


def resolution_run_key(offer: Offer, entry: str = "") -> str:
    """``stage_run_key("resolve", offer_id, input_hash, RESOLVE_VERSION)``."""
    input_hash = resolution_input_hash(offer, entry)
    return stage_run_key(RESOLVE_STAGE, offer.id, input_hash, RESOLVE_VERSION)
