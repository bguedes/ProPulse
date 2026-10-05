"""The drafted answers merged with Bruno's edits, and the edits themselves (story 3.8).

:class:`AnswerBook` reads an Offer's current open questions (from the field list the resolver
answers: observed when a read of its form is stored, else anticipated from its apply URL, else
its listing URL, as a string, never fetched; story 6.4), its latest answer draft and the edits
stored against its Application, and merges them with :func:`propulse.domain.answers.merge`: an
edit wins over the draft, and a regeneration never overwrites it.

:meth:`AnswerBook.edit` stores Bruno's text for one open question, over his earlier one;
:meth:`AnswerBook.clear` removes it, so the draft shows again. Neither calls a model. An edit of
a field that is not one of the Offer's current open questions is refused; a clear is refused
only for a field neither asked nor edited. Each change is recorded by Bruno as
``offer.answer_edited`` or ``offer.answer_edit_cleared``, with the field's index (``-1`` when no
longer asked) and the text's length only: never a label or a text.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.answers import (
    MAX_EDIT_LENGTH,
    AnswerDraft,
    AnswerEdit,
    AnswerField,
    AnswerView,
    merge,
    open_questions,
)
from propulse.domain.applications import Application
from propulse.domain.components import Component
from propulse.domain.offers import Offer
from propulse.pipeline.field_lists import ANTICIPATED, FieldLists, ResolvedList
from propulse.ports.answers import AnswerDraftRepository, AnswerEditRepository
from propulse.ports.applications import ApplicationRepository
from propulse.ports.errors import AnswerFieldNotFound, OfferNotHydrated
from propulse.ports.scoring import ScoreRepository

EDITED_EVENT: Final = "offer.answer_edited"
CLEARED_EVENT: Final = "offer.answer_edit_cleared"
READ_BACK_FAILED_EVENT: Final = "offer.answer_read_back_failed"

type Find = Callable[[UUID | int], Offer]


def offer_questions(offer: Offer, lists: FieldLists = ANTICIPATED) -> tuple[AnswerField, ...]:
    """The Offer's current open questions, from the field list ``lists`` resolves for it."""
    return open_questions(lists.current(offer))


def _budgets(resolved: ResolvedList) -> dict[str, int]:
    return {question.label: question.char_budget for question in open_questions(resolved.target)}


class AnswerBook:
    """Reads the merged answers of an Offer and writes Bruno's edits."""

    def __init__(
        self,
        find: Find,
        applications: ApplicationRepository,
        drafts: AnswerDraftRepository,
        edits: AnswerEditRepository,
        scores: ScoreRepository,
        *,
        field_lists: FieldLists = ANTICIPATED,
    ) -> None:
        """Wire the book.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            applications: The Applications, one per hydrated Offer.
            drafts: The append-only answer drafts.
            edits: Bruno's edits, stored against the Application.
            scores: The Scores, for each Offer's current ``target_language``.
            field_lists: The resolver of each Offer's field list (story 6.4); anticipated
                only by default.
        """
        self._find = find
        self._applications = applications
        self._drafts = drafts
        self._edits = edits
        self._scores = scores
        self._lists = field_lists

    def views(
        self, offer: Offer, resolved: ResolvedList | None = None
    ) -> tuple[AnswerView, ...] | None:
        """The Offer's open questions, each draft merged with Bruno's edit.

        Returns:
            One view per open question, in order, then one per edit of a field no longer
            asked; empty without either; ``None`` while the Offer has neither a draft nor an
            edit.

        Raises:
            StoreError: The store could not be read.
        """
        return self.read(offer, resolved)[0]

    def read(
        self, offer: Offer, resolved: ResolvedList | None = None
    ) -> tuple[tuple[AnswerView, ...] | None, AnswerDraft | None]:
        """:meth:`views`, and the latest draft they merge (story 3.9A reads its run key).

        Returns:
            The views, as :meth:`views` answers them, and the Offer's latest draft; ``None``
            for the draft when it has no open question and no edit, or before its first draft.

        Args:
            offer: The Offer.
            resolved: Its field list, when the caller resolved it already (one list per
                request); resolved here otherwise.

        Raises:
            StoreError: The store could not be read.
        """
        listed = self._lists.resolve(offer) if resolved is None else resolved
        fields = open_questions(listed.target)
        edits = self._edits_of(offer)
        if not fields and not edits:
            return (), None
        score = self._scores.current([offer.id]).get(offer.id)
        language = None if score is None else score.target_language
        draft = self._drafts.current(offer.id)
        views = merge(fields, draft, edits, language=language, aliases=listed.aliases)
        return views, draft

    def edit(self, ref: UUID | int, field: str, text: str) -> AnswerView:
        """Store ``text`` as Bruno's answer to ``field``, over his earlier one.

        The answer is read back merged; when that read fails after the write, it is built
        from the written edit alone.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            AnswerFieldNotFound: ``field`` is not one of its current open questions.
            OfferNotHydrated: It has no Application yet.
            StoreError: The store could not be read or written.
        """
        offer, index, application, resolved = self._target(ref, field, asked_only=True)
        budget = _budgets(resolved).get(field, MAX_EDIT_LENGTH)
        written = self._edits.put(application.id, field, text, char_budget=budget)
        self._record(EDITED_EVENT, offer, index, len(text))
        fallback = merge((AnswerField(label=field, char_budget=budget),), None, (written,))
        return self._view(offer, field, fallback[0] if fallback else None, resolved)

    def clear(self, ref: UUID | int, field: str) -> AnswerView:
        """Remove Bruno's answer to ``field``, so the draft shows again.

        Any field holding an edit may be cleared, one no longer asked included.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            AnswerFieldNotFound: ``field`` is neither asked nor edited.
            OfferNotHydrated: It has no Application yet.
            StoreError: The store could not be written.
        """
        offer, index, application, resolved = self._target(ref, field, asked_only=False)
        removed = self._edits.clear(application.id, field)
        for earlier, now in resolved.aliases.items():  # an edit kept under an earlier label
            if now == field:
                removed = self._edits.clear(application.id, earlier) or removed
        self._record(CLEARED_EVENT, offer, index, None, removed=removed)
        return self._view(offer, field, None, resolved)

    def _edits_of(self, offer: Offer) -> tuple[AnswerEdit, ...]:
        application = self._applications.for_offer(offer.id)
        return () if application is None else self._edits.for_application(application.id)

    def _target(
        self, ref: UUID | int, field: str, *, asked_only: bool
    ) -> tuple[Offer, int, Application, ResolvedList]:
        """The Offer, the field's index, the Application and the field list.

        The index is ``-1`` for a field no longer asked; the list is resolved once.
        """
        offer = self._find(ref)
        resolved = self._lists.resolve(offer)
        labels = [question.label for question in open_questions(resolved.target)]
        application = self._applications.for_offer(offer.id)
        if field in labels:
            if application is None:
                raise OfferNotHydrated(offer.display_no)
            return offer, labels.index(field), application, resolved
        if asked_only or application is None:
            raise AnswerFieldNotFound(offer.display_no)
        edited = {edit.field for edit in self._edits.for_application(application.id)}
        if field not in edited:
            raise AnswerFieldNotFound(offer.display_no)
        return offer, -1, application, resolved

    def _view(
        self, offer: Offer, field: str, fallback: AnswerView | None, resolved: ResolvedList
    ) -> AnswerView:
        """The field's view, read back; ``fallback`` (else an empty view) when none is found.

        A read that fails is recorded by type and answered with ``fallback`` when there is one.
        """
        try:
            views = self.views(offer, resolved) or ()
        except Exception as err:  # the write is done: answer what was written
            if fallback is None:
                raise
            observability.emit(
                READ_BACK_FAILED_EVENT,
                component=Component.ANSWER_DRAFTER,
                level="error",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return fallback
        for view in views:
            if view.field == field:
                return view
        budget = _budgets(resolved).get(field, MAX_EDIT_LENGTH)
        return fallback or AnswerView(field=field, char_budget=budget)

    @staticmethod
    def _record(
        event: str, offer: Offer, index: int, length: int | None, *, removed: bool = True
    ) -> None:
        payload: dict[str, int | bool] = {"field_index": index}
        if length is not None:
            payload["length"] = length
        else:
            payload["removed"] = removed
        observability.emit(
            event,
            component=Component.ANSWER_DRAFTER,
            actor="bruno",
            offer_id=offer.id,
            payload=payload,
        )
