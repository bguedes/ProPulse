"""Hidden Offers on Bruno's word (quick fix QF-1): list them, count them, show one again.

:meth:`HiddenOfferService.unhide` appends an ``unhidden`` marker when the Offer is hidden and
records ``offer.unhidden``, by Bruno; unhiding a visible Offer writes and records nothing. The
Offer is then back in every list, and may be hydrated and generated for again.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.offers import Offer
from propulse.ports.offers import HiddenOfferRepository

UNHIDDEN_EVENT: Final = "offer.unhidden"

type Find = Callable[[UUID | int], Offer]


class HiddenOfferService:
    """The hidden Offers, through the store and the Offer look-up."""

    def __init__(self, repository: HiddenOfferRepository, find: Find) -> None:
        """Wire the service.

        Args:
            repository: The hidden Offers' store.
            find: One Offer by id or number, hidden or not; raises ``OfferNotFound``.
        """
        self._repository = repository
        self._find = find

    def list(self) -> list[Offer]:
        """Every hidden Offer, newest number first.

        Raises:
            StoreError: The store could not be read.
        """
        return self._repository.hidden()

    def chrome_hidden_count(self) -> int:
        """How many Offers are hidden as digest chrome.

        Raises:
            StoreError: The store could not be read.
        """
        return self._repository.chrome_hidden_count()

    def unhide(self, ref: UUID | int) -> Offer:
        """Show the Offer ``ref`` again; answer it as now stored.

        Raises:
            OfferNotFound: No Offer matches.
            StoreError: The store could not be read or written.
        """
        found = self._find(ref)
        if self._repository.unhide(found.id):
            observability.emit(
                UNHIDDEN_EVENT,
                component=Component.API,
                actor="bruno",
                offer_id=found.id,
                status="unhidden",
                payload={"display_no": found.display_no},
            )
        return self._find(found.id)
