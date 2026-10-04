"""The Ensemble's demo service: find an Offer by number or id, then run the Ensemble on it.

It backs ``POST /api/offers/{ref}/ensemble`` and ``offer ensemble N`` (story 4.1). It persists
nothing: the candidates are returned, never stored, gated or judged (stories 4.2 and 4.3). One
run per Offer at a time: a second request while one runs is refused, never queued, so a retried
request cannot start three more calls on the same Offer.
"""

import threading
from collections.abc import Callable
from uuid import UUID

from propulse.domain.ensemble import EnsembleRun
from propulse.domain.offers import Offer
from propulse.ports.errors import EnsembleBusy

type Find = Callable[[UUID | int], Offer]
type RunEnsemble = Callable[[Offer], EnsembleRun]


class EnsembleService:
    """Runs the Ensemble on one Offer, found by its number or its id, one run per Offer."""

    def __init__(self, find: Find, run: RunEnsemble) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            run: The Ensemble's ``run(offer)``.
        """
        self._find = find
        self._run = run
        self._guard = threading.Lock()
        self._running: set[UUID] = set()

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRun]:
        """Run the Ensemble on the Offer ``ref``, unless a run of it is in progress.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            EnsembleBusy: The Ensemble is already running on this Offer; nothing was started.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        with self._guard:
            if offer.id in self._running:
                raise EnsembleBusy(offer.display_no)
            self._running.add(offer.id)
        try:
            return offer, self._run(offer)
        finally:
            with self._guard:
                self._running.discard(offer.id)
