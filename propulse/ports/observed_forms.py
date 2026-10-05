"""The observed form port (story 6.4, AD-7): field lists read from the forms, append-only.

An observed list is stored against the ATS type, the employer and the form
(:class:`~propulse.domain.form_keys.FormKey`), never against the Offer alone, so a second Offer
whose apply URL leads to the same form starts from it with no browser. Rows are never changed or
deleted; the latest row of a key is its current list.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.ats import AtsTarget
from propulse.domain.driver import ObservedForm
from propulse.domain.form_keys import FormKey


class ObservedFormRepository(Protocol):
    """The observed field lists, one row per storable read, never changed."""

    def add(self, key: FormKey, *, offer_id: UUID, target: AtsTarget, form: ObservedForm) -> None:
        """Append the observed list ``target`` of ``key``, read for ``offer_id`` from ``form``.

        Only what :func:`~propulse.domain.observed_fields.stored_form` keeps of ``form`` is
        written.

        Raises:
            StoreError: The row could not be written; nothing was.
        """
        ...

    def history(self, key: FormKey) -> tuple[AtsTarget, ...]:
        """Every observed list of ``key``, oldest first; empty before its first read.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def latest(self, key: FormKey) -> AtsTarget | None:
        """The latest observed list of ``key``, or ``None`` before its first read.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def form_of(self, key: FormKey, observed_at: str) -> ObservedForm | None:
        """The stored controls of the read of ``key`` that produced the list of ``observed_at``.

        A snapshot's observed list names its read by its host, its ``observed_at`` and the
        Offer's form key (story 6.5); ``None`` when no such read is stored.

        Raises:
            StoreError: The store could not be read.
        """
        ...
