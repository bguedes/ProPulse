"""The Application port: one Application per Offer (AD-28, story 3.2).

The pipeline creates an Offer's Application in the unit of work of its first hydration, through
:class:`propulse.ports.offers.OfferRepository`; this port only reads them back. No status is
set through it: later stories add named transitions.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.applications import Application


class ApplicationRepository(Protocol):
    """Reads the Applications."""

    def for_offer(self, offer_id: UUID) -> Application | None:
        """The Offer's Application, or ``None`` before its first hydration.

        Raises:
            StoreError: The store could not be read.
        """
        ...
