"""The match decisions' port: Bruno's append-only confirmations and rejections (story 8.4b).

One row per decision about one resolution candidate for one Offer. Nothing is ever updated or
deleted; the current proposal is derived from the decisions, never stored.
"""

from collections.abc import Collection, Mapping
from typing import Protocol
from uuid import UUID

from propulse.domain.offers import OfferHydration
from propulse.domain.posting_match import MatchDecision, NewMatchDecision, Reverted


class PostingMatchRepository(Protocol):
    """Appends match decisions and reads them back."""

    def add(self, decision: NewMatchDecision) -> MatchDecision:
        """Append ``decision``.

        Raises:
            StoreError: The store could not be written; nothing was written.
        """
        ...

    def for_offer(self, offer_id: UUID) -> tuple[MatchDecision, ...]:
        """Every decision stored for the Offer, oldest first.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def for_offers(self, offer_ids: Collection[UUID]) -> Mapping[UUID, tuple[MatchDecision, ...]]:
        """Each Offer's decisions, oldest first; an Offer without one is absent.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class MatchHydrationRepository(Protocol):
    """Writes a match decision and the Offer's text it decides, in one unit (story 9.3)."""

    def confirm(
        self, decision: NewMatchDecision, *, description: str, apply_url: str
    ) -> OfferHydration | None:
        """Store the text as ``driven``, the Application if it is the first, and ``decision``.

        One unit of work, and only while the Offer is ``snippet_only`` (a compare-and-set).

        Returns:
            What the hydration did; ``None`` when the Offer is missing or no longer
            ``snippet_only``, and nothing was written.

        Raises:
            StoreError: The store could not be read or written; nothing was.
        """
        ...

    def revert(self, decision: NewMatchDecision, *, description: str) -> Reverted | None:
        """Make a ``driven`` Offer holding ``description`` ``snippet_only`` again, in one unit.

        Its text and apply URL are cleared, ``decision`` is appended, and its Application, if
        any, records ``posting_rejected`` back to ``identified``.

        Returns:
            What the revert did; ``None`` when the Offer is missing, not ``driven`` or holds
            another text, and nothing was written.

        Raises:
            MatchKeptSubmitted: Its Application is marked submitted; nothing was written.
            StoreError: The store could not be read or written; nothing was.
        """
        ...
