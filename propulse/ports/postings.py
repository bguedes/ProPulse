"""The posting reads' port: append-only reads of resolution candidates (story 8.4a).

One row per read: the Offer, the resolution attempt's run key, the candidate's rank, how the
read ended and, when ``ok``, the description and the apply URL. Nothing is ever updated or
deleted; a retried read is a new row. The Offer itself is never written.
"""

from collections.abc import Collection
from typing import Protocol
from uuid import UUID

from propulse.domain.postings import PostingRead, StoredPostingRead


class PostingReadRepository(Protocol):
    """Appends posting reads and reads them back."""

    def add(self, offer_id: UUID, run_key: str, rank: int, read: PostingRead) -> StoredPostingRead:
        """Append ``read`` of the candidate ``rank`` of the attempt ``run_key``.

        Raises:
            StoreError: The store could not be written; nothing was written.
        """
        ...

    def latest_ok_for(self, offer_id: UUID, run_key: str, rank: int) -> StoredPostingRead | None:
        """The last ``ok`` read of that candidate, or ``None`` when none is stored.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def latest_for(self, offer_id: UUID, run_key: str, rank: int) -> StoredPostingRead | None:
        """The last read of that candidate, whatever its status, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def ok_for_offers(self, offer_ids: Collection[UUID]) -> list[StoredPostingRead]:
        """Every ``ok`` read of those Offers, oldest first, for the list (story 8.4b).

        Raises:
            StoreError: The store could not be read.
        """
        ...
