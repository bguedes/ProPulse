"""The scoring ports: Bruno's versioned criteria and the append-only Scores (story 2.4).

Both stores only ever append. An Offer's current Score is its latest ``offer_scores`` row.
"""

from collections.abc import Iterable
from typing import Protocol
from uuid import UUID

from propulse.domain.scoring import Criteria, CriteriaVersion, NewOfferScore, OfferScore


class CriteriaRepository(Protocol):
    """Append-only versions of Bruno's criteria."""

    def add(self, criteria: Criteria) -> CriteriaVersion:
        """Store ``criteria`` as the next version.

        Raises:
            StoreError: The version could not be written; nothing was.
        """
        ...

    def current(self) -> CriteriaVersion | None:
        """The latest version, or ``None`` before the first.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class ScoreRepository(Protocol):
    """One row per scoring run, never changed."""

    def add(self, score: NewOfferScore) -> OfferScore:
        """Append ``score``, dated now.

        Raises:
            StoreError: The row could not be written (its run key exists, included); nothing
                was.
        """
        ...

    def latest_cached(self, cache_key: str) -> OfferScore | None:
        """The latest row whose cache key is ``cache_key``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def current(self, offer_ids: Iterable[UUID]) -> dict[UUID, OfferScore]:
        """Each given Offer's latest row, by Offer id; an unscored Offer is absent.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def stale_or_unscored(self) -> list[UUID]:
        """The Offers without a row, or whose latest row used an older criteria or CV version.

        In the order they were stored. An Offer with too little text to score
        (:func:`propulse.domain.scorable.has_insufficient_text`) is left out, so no sweep queues
        it again (quick fix QF-2).

        Raises:
            StoreError: The store could not be read.
        """
        ...
