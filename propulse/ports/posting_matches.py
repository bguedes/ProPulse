"""The match decisions' port: Bruno's append-only confirmations and rejections (story 8.4b).

One row per decision about one resolution candidate for one Offer. Nothing is ever updated or
deleted; the current proposal is derived from the decisions, never stored.
"""

from collections.abc import Collection, Mapping
from typing import Protocol
from uuid import UUID

from propulse.domain.posting_match import MatchDecision, NewMatchDecision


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
