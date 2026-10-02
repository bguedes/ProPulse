"""The resolution attempts' port: append-only attempts and their candidates (story 8.3b).

One attempt per resolution run key: the offer, the registry employer, how it ended, the
index's cause, and its candidates, best first. Nothing is ever updated or deleted; a later
attempt is a new row.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.resolution import Candidate, NewResolutionAttempt, ResolutionAttempt


class ResolutionRepository(Protocol):
    """Appends resolution attempts and reads them back."""

    def add_attempt(
        self, attempt: NewResolutionAttempt, candidates: tuple[Candidate, ...]
    ) -> ResolutionAttempt:
        """Append ``attempt`` and its ``candidates`` in one unit of work.

        Raises:
            StoreError: The store could not be written, or the run key is already stored;
                nothing was written.
        """
        ...

    def exists(self, run_key: str) -> bool:
        """Whether an attempt with ``run_key`` is stored.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def due(self, threshold: int, retry_before: str) -> list[UUID]:
        """The Offers a sweep should resolve, or whose top candidate it should read, in order.

        Those whose latest Score is at or above ``threshold`` and which have no attempt, or
        whose latest attempt is ``employer_unreachable`` and was stored before
        ``retry_before`` (UTC ISO-8601 with a trailing ``Z``), or whose latest attempt is
        ``candidates_found`` and whose top candidate has no ``ok`` posting read, and was never
        read or was last read ``unreachable`` before ``retry_before`` (story 8.4a). Companies
        are not filtered.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def latest_for_offer(self, offer_id: UUID) -> ResolutionAttempt | None:
        """The offer's latest attempt with its candidates, or ``None`` before the first.

        Raises:
            StoreError: The store could not be read.
        """
        ...
