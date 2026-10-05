"""The answer ports (story 3.8): the append-only drafts, and Bruno's edits beside them.

One draft row per drafting run, never changed; an Offer's current draft is its latest row.
Bruno's edits are stored against the Application, one current text per field, overwritten by
the next edit of that field and removed when he clears it. No draft ever writes an edit.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.answers import AnswerDraft, AnswerEdit, NewAnswerDraft


class AnswerDraftRepository(Protocol):
    """One row per drafting run, never changed."""

    def add(self, draft: NewAnswerDraft) -> AnswerDraft:
        """Append ``draft``, dated now.

        Raises:
            StoreError: The row could not be written (its run key exists, included); nothing
                was.
        """
        ...

    def latest_cached(self, cache_key: str) -> AnswerDraft | None:
        """The latest row whose cache key is ``cache_key``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def current(self, offer_id: UUID) -> AnswerDraft | None:
        """The Offer's latest row, or ``None`` before its first draft.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class AnswerEditRepository(Protocol):
    """Bruno's edits: one current text per Application and field."""

    def for_application(self, application_id: UUID) -> tuple[AnswerEdit, ...]:
        """Every current edit of the Application, by field.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def put(
        self, application_id: UUID, field: str, text: str, *, char_budget: int | None = None
    ) -> AnswerEdit:
        """Store ``text`` as the field's current edit, dated now, over any earlier one.

        ``char_budget`` is the question's budget as he wrote it (story 9.2).

        Raises:
            StoreError: The edit could not be written; nothing was.
        """
        ...

    def clear(self, application_id: UUID, field: str) -> bool:
        """Remove the field's edit.

        Returns:
            Whether there was one.

        Raises:
            StoreError: The store could not be written.
        """
        ...
