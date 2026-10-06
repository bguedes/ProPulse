"""The pre-fill port (story 6.5): what each pre-fill typed where, append-only, per Application.

One row per pre-fill: the Application, its Offer, the package version typed from, the driver's
status and the :class:`~propulse.domain.prefill.PrefillOutcome`, which never holds a value. The
Brief shows the latest while the window is open, even after a reload (decision 4).

Story 6.6: after a pre-fill that ended ``page_acted``, the next one waits until Bruno says he
checked the employer's site; that acknowledgement is appended too, never changed.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.prefill import PrefillOutcome
from propulse.domain.prefill_press import DraftingRecord


class PrefillRepository(Protocol):
    """The pre-fill outcomes, one row each, never changed."""

    def add(self, outcome: PrefillOutcome, *, offer_id: UUID) -> None:
        """Append ``outcome``, a pre-fill of the form of Offer ``offer_id``.

        Raises:
            StoreError: The row could not be written; nothing was.
        """
        ...

    def latest(self, application_id: UUID) -> PrefillOutcome | None:
        """The Application's latest pre-fill outcome, or ``None`` before its first.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def acknowledge(
        self, application_id: UUID, *, offer_id: UUID, package_version: int, at: str
    ) -> None:
        """Append that Bruno checked the employer's site after the latest pre-fill.

        Raises:
            StoreError: The row could not be written; nothing was.
        """
        ...

    def record_drafting(
        self, application_id: UUID, *, offer_id: UUID, record: DraftingRecord
    ) -> None:
        """Append a press's drafting stop (story 9.5): its job, for which read, and when.

        Raises:
            StoreError: The row could not be written; nothing was.
        """
        ...

    def latest_drafting(self, application_id: UUID) -> DraftingRecord | None:
        """The Application's latest drafting record, or ``None`` before one.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def acknowledged(self, application_id: UUID) -> bool:
        """Whether the latest row, drafting records aside, is an acknowledgement.

        Raises:
            StoreError: The store could not be read.
        """
        ...
