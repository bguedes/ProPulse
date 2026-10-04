"""The Ensemble's service: find an Offer by number or id, then run the Ensemble or read its run.

It backs ``POST /api/offers/{ref}/ensemble`` and ``offer ensemble N`` (stories 4.1 to 4.3), and
``GET /api/offers/{ref}/ensemble/latest`` (story 4.3), and generation's adapt step when
``PROPULSE_ENSEMBLE`` is on (story 4.3b). A run is stored once it ends, and what
is answered is the stored run, read back as written; the latest run is read from the store,
never recomputed. One run per Offer at a time: a second request while one runs is refused,
never queued, so a retried request cannot start more calls on the same Offer.
"""

import threading
from collections.abc import Callable
from uuid import UUID

from propulse.domain.ensemble_record import EnsembleRecord
from propulse.domain.offers import Offer
from propulse.ports.errors import EnsembleBusy

type Find = Callable[[UUID | int], Offer]
type RunEnsemble = Callable[[Offer], EnsembleRecord]
type LatestRun = Callable[[UUID], EnsembleRecord | None]


class EnsembleService:
    """Runs the Ensemble on one Offer, one run per Offer, and reads its latest stored run."""

    def __init__(self, find: Find, run: RunEnsemble, latest: LatestRun) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            run: The Ensemble's ``record(offer)``: runs it and answers the stored run.
            latest: The Offer's latest stored run, or ``None``.
        """
        self._find = find
        self._run = run
        self._latest = latest
        self._guard = threading.Lock()
        self._running: set[UUID] = set()

    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        """Run the Ensemble on the Offer ``ref``, unless a run of it is in progress.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            EnsembleBusy: The Ensemble is already running on this Offer; nothing was started.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read, or the run could not be stored.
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

    def latest(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord | None]:
        """The Offer ``ref`` and its latest stored run, or ``None`` before its first.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        return offer, self._latest(offer.id)
