"""What an answers-only run drafts, and what it keeps (story 9.2).

When the questions of a form change after generation (a read of the form, a re-read), the
drafted answers go stale. An answers-only run redoes only the answers, against the stored
adaptation, and :func:`plan_answers` decides, without a model call, which questions it sends to
the drafter:

- a draft whose question has the same cleaned label (stripped of surrounding whitespace), the
  same budget and the same target language, and that the claim check read, is **kept** as it
  is, its flags included, provided the previous draft was made in the current context (the same
  adaptation, Offer text, criteria and configuration: the caller checks its cache key); it is
  only relabelled to the current label when the two differ by whitespace;
- every other question, **new or changed**, and every draft the claim check never read, is
  **drafted**, in one call, as the full run redrafts an unchecked draft;
- two current questions whose cleaned labels collide are drafted once: the later one gets the
  earlier one's answer, under its own label;
- a drafted question is **changed** when the previous draft answered it under the same label
  with another budget, or under an earlier label the form control's reference follows (the 6.4
  aliases); the count is reported, and an edit of it is flagged by its own recorded budget
  and label (:func:`propulse.domain.answers.merge`), never by the draft.

Bruno's edits are never read or written here: they live beside the drafts and always win
(AD-23). The plan is pure; it names labels and budgets only.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from propulse.domain.answers import (
    AnswerDraft,
    AnswerField,
    AnswerLanguage,
    DraftedAnswer,
    is_over_budget,
)


def _clean(label: str) -> str:
    return label.strip()


@dataclass(frozen=True)
class AnswerPlan:
    """An answers-only run's plan.

    Attributes:
        fields: The current open questions, in order.
        kept: The answers kept, by current label.
        to_draft: The questions to send to the drafter, in the fields' order, each cleaned
            label once.
        changed: The current labels of the drafted questions that changed (label or budget).
        twins: Each later question whose cleaned label collides with an earlier one, mapped
            to that earlier one's label: it gets the same answer.
    """

    fields: tuple[AnswerField, ...]
    kept: Mapping[str, DraftedAnswer] = field(default_factory=dict)
    to_draft: tuple[AnswerField, ...] = ()
    changed: frozenset[str] = frozenset()
    twins: Mapping[str, str] = field(default_factory=dict)

    @property
    def drafted_labels(self) -> tuple[str, ...]:
        """The current labels this run drafts, twins included, in the fields' order."""
        sent = {question.label for question in self.to_draft}
        return tuple(
            question.label
            for question in self.fields
            if question.label in sent or self.twins.get(question.label) in sent
        )

    def merged(self, drafted: Iterable[DraftedAnswer]) -> tuple[DraftedAnswer, ...]:
        """Every current question's answer, in order: kept, else drafted (a twin's copied).

        Args:
            drafted: The new answers, by the label they answer; a question left without one
                (the drafter skipped it) has no answer.
        """
        new = {answer.field: answer for answer in drafted}
        answers: list[DraftedAnswer] = []
        for question in self.fields:
            kept = self.kept.get(question.label)
            if kept is not None:
                answers.append(kept)
                continue
            fresh = new.get(self.twins.get(question.label, question.label))
            if fresh is not None:
                answers.append(
                    fresh
                    if fresh.field == question.label
                    else fresh.model_copy(
                        update={
                            "field": question.label,
                            "char_budget": question.char_budget,
                            "over_budget": is_over_budget(fresh.text, question.char_budget),
                        }
                    )
                )
        return tuple(answers)


def plan_answers(
    fields: Iterable[AnswerField],
    previous: AnswerDraft | None,
    *,
    target_language: AnswerLanguage,
    aliases: Mapping[str, str],
    reusable: bool,
) -> AnswerPlan:
    """Which questions to keep and which to draft; see the module docstring.

    Args:
        fields: The Offer's current open questions, in order.
        previous: The Offer's current draft, or ``None`` before the first.
        target_language: The language of the stored adaptation.
        aliases: Earlier labels of the current questions, mapped to their current label.
        reusable: Whether ``previous`` was made in the current context; when not, nothing is
            kept, but changed questions are still named.
    """
    wanted = tuple(fields)
    earlier: dict[str, DraftedAnswer] = {}
    if previous is not None:
        for answer in previous.answers:
            earlier.setdefault(_clean(answer.field), answer)
    usable = reusable and previous is not None and previous.target_language == target_language
    moved_to = {_clean(now) for before, now in aliases.items() if _clean(before) in earlier}
    kept: dict[str, DraftedAnswer] = {}
    to_draft: list[AnswerField] = []
    changed: set[str] = set()
    first: dict[str, str] = {}
    twins: dict[str, str] = {}
    for question in wanted:
        cleaned = _clean(question.label)
        before = earlier.get(cleaned)
        keep = usable and before is not None and before.claim_check is not None
        if keep and before is not None and before.char_budget == question.char_budget:
            kept[question.label] = (
                before
                if before.field == question.label
                else before.model_copy(update={"field": question.label})
            )
            continue
        if cleaned in first:
            twins[question.label] = first[cleaned]
        else:
            first[cleaned] = question.label
            to_draft.append(question)
        budget_moved = before is not None and before.char_budget != question.char_budget
        if budget_moved or (before is None and _clean(question.label) in moved_to):
            changed.add(question.label)
    return AnswerPlan(
        fields=wanted,
        kept=kept,
        to_draft=tuple(to_draft),
        changed=frozenset(changed),
        twins=twins,
    )
