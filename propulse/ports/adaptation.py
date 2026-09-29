"""The adaptation ports: the append-only adapted CVs of story 3.1, and their rejections.

One row per adaptation run, never changed. An Offer's current adaptation is its latest row.
A run whose every attempt failed the claim gate (story 3.4) is a rejection, stored apart so
that nothing reading adaptations can ever export it.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.adaptation import Adaptation, NewAdaptation, NewRejection, Rejection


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

    def current(self, offer_id: UUID) -> Adaptation | None:
        """The Offer's latest row, or ``None`` before its first adaptation.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class RejectionRepository(Protocol):
    """One row per rejected adaptation run, never changed."""

    def add(self, rejection: NewRejection) -> Rejection:
        """Append ``rejection``, dated now.

        Raises:
            StoreError: The row could not be written (its run key exists, included); nothing
                was.
        """
        ...

    def latest_cached(self, cache_key: str) -> Rejection | None:
        """The latest rejection whose cache key is ``cache_key``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...
