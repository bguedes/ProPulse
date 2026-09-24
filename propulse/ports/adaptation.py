"""The adaptation port: the append-only adapted CVs of story 3.1.

One row per adaptation run, never changed. An Offer's current adaptation is its latest row.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.adaptation import Adaptation, NewAdaptation
from propulse.domain.offers import TargetLanguage


class AdaptationRepository(Protocol):
    """One row per adaptation run, never changed."""

    def add(self, adaptation: NewAdaptation) -> Adaptation:
        """Append ``adaptation``, dated now.

        Raises:
            StoreError: The row could not be written (its run key exists, included); nothing
                was.
        """
        ...

    def latest_cached(self, cache_key: str) -> Adaptation | None:
        """The latest row whose cache key is ``cache_key``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def latest_matching(
        self, offer_id: UUID, *, cv_version: int, target_language: TargetLanguage
    ) -> Adaptation | None:
        """The Offer's latest row built from ``cv_version`` in ``target_language``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def current(self, offer_id: UUID) -> Adaptation | None:
        """The Offer's latest row, or ``None`` before its first adaptation.

        Raises:
            StoreError: The store could not be read.
        """
        ...
