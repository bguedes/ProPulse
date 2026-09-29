"""The Offer port: the ``offers`` store every source writes to (stories 2.3 and 2.10).

:class:`OfferRepository` deduplicates on two keys: the source plus its native id, then the
content fingerprint. A duplicate writes nothing and returns the Offer already stored, except
that a ``snippet_only`` duplicate takes the text of a hydrated add (story 3.2).
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.offers import Hydration, Offer, OfferAddOutcome, OfferHydration, RawOffer


class OfferRepository(Protocol):
    """Stores Offers, numbered and deduplicated."""

    def add(
        self,
        raw: RawOffer,
        *,
        hydration: Hydration,
        description: str | None,
        apply_url: str | None = None,
    ) -> OfferAddOutcome:
        """Store ``raw`` as the next Offer, unless it duplicates one already stored.

        The next ``display_no`` is ``max + 1``, read and inserted in one unit of work. A
        ``snippet_only`` duplicate of a hydrated add takes its text and apply URL instead. An
        Offer stored hydrated, or hydrated so, gets its Application in the same unit of work.

        Args:
            raw: The Offer as its source gave it.
            hydration: How complete its text is.
            description: Its full text, when known.
            apply_url: The apply URL, as given, stored on a duplicate this add hydrates; a new
                Offer does not take it (its listing URL is the one given).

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

    def hydrate(
        self,
        offer_id: UUID,
        *,
        description: str,
        apply_url: str | None,
        hydration: Hydration,
    ) -> OfferHydration | None:
        """Set the Offer's full text and hydration, and its apply URL when one is given (3.2).

        The Offer's first hydration creates its ``identified`` Application in the same unit of
        work.

        Returns:
            What the hydration did; ``None`` when no Offer has ``offer_id``.

        Raises:
            StoreError: The store could not be read or written; nothing was.
        """
        ...
