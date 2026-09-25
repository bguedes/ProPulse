"""The Offer port: the ``offers`` store every source writes to (stories 2.3 and 2.10).

:class:`OfferRepository` deduplicates on two keys: the source plus its native id, then the
content fingerprint. A duplicate writes nothing and returns the Offer already stored.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.offers import Hydration, Offer, OfferAddOutcome, RawOffer


class OfferRepository(Protocol):
    """Stores Offers, numbered and deduplicated."""

    def add(
        self, raw: RawOffer, *, hydration: Hydration, description: str | None
    ) -> OfferAddOutcome:
        """Store ``raw`` as the next Offer, unless it duplicates one already stored.

        The next ``display_no`` is ``max + 1``, read and inserted in one unit of work.

        Args:
            raw: The Offer as its source gave it.
            hydration: How complete its text is.
            description: Its full text, when known.

        Returns:
            The Offer now stored, and whether it was created.

        Raises:
            StoreError: The Offer could not be written; nothing was.
        """
        ...

    def get(self, offer_id: UUID) -> Offer | None:
        """The Offer with ``offer_id``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def get_by_display_no(self, display_no: int) -> Offer | None:
        """The Offer numbered ``display_no``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def list(self) -> list[Offer]:
        """Every Offer, newest ``display_no`` first.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def set_dream(self, offer_id: UUID, is_dream: bool) -> tuple[Offer, bool] | None:
        """Set the dream flag of the Offer with ``offer_id`` (story 2.6).

        Returns:
            The Offer as now stored and whether the flag changed; ``None`` when no Offer has
            ``offer_id``.

        Raises:
            StoreError: The store could not be read or written; nothing was.
        """
        ...
