"""Drafted answers to the open questions a form is expected to ask (story 3.8).

The fields are the ``open_question`` entries of an Offer's anticipated field list
(:func:`open_questions`), in order, each with its label and character budget. One
``ANSWER_DRAFTER`` call answers every one of them (:class:`DraftOutput`); each answer is kept as a
:class:`DraftedAnswer` carrying its flags: over its budget, the tone rules it breaks, the
language it was detected in when that is not the Offer's ``target_language``, and the claims it
invents about Bruno (``claim_check``: ``passed``, ``flagged``, or ``None`` when it was not
checked: a draft stored before the check existed, or one whose extractor call failed).

:class:`AnswerInputs` names everything a draft depends on, so its run key follows each of them.
:class:`NewAnswerDraft` is one run's drafts before the store dates them; :class:`AnswerDraft` is
the stored, append-only row. An Offer's current draft is its latest row.

Bruno's edits are stored against the Application, outside the drafts (:class:`AnswerEdit`, one
current text per field). :func:`merge` projects the current open questions, the latest draft and
the edits into the :class:`AnswerView` s the Offer detail answers: an edit wins over the draft,
the budget, tone and language flags are computed on the text shown, the claim flags are the
draft's and shown only while the draft is (an edit is Bruno's own words), ``draft_changed``
says a draft was regenerated after the edit, ``stale`` that the draft was made for another
language or other questions, ``question_changed`` that the question an edit answers changed since
(story 9.2: another label or budget), and an edit of a field no longer asked is kept (``asked:
false``). A regeneration never overwrites an edit.

This module does not import :mod:`propulse.domain.offers`, which imports it.
"""

import json
from collections.abc import Callable, Iterable, Mapping
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.ats import AtsTarget, FieldKind
from propulse.domain.claim_diff import InventedClaim
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.language import detect
from propulse.domain.run_keys import KEY_SEPARATOR, stage_run_key
from propulse.domain.tone import ToneViolation, check_text

STAGE: Final = "answers"
ANSWERS_SCOPE: Final = "answers"
"""The scope an answers-only run's key names (story 9.2)."""
MAX_EDIT_LENGTH: Final = 20_000
"""The most characters an edited answer may hold."""
_KEY_PATTERN: Final = r"^[0-9a-f]{16}$"

type AnswerLanguage = Literal["en", "fr"]
"""An Offer's ``target_language``; the same values as ``propulse.domain.offers.TargetLanguage``."""

type ClaimCheck = Literal["passed", "flagged"]
"""The claim check's verdict on one drafted answer; ``None`` where it is used means unchecked."""


def is_over_budget(text: str, budget: int) -> bool:
    """Whether ``text`` holds more Unicode code points than ``budget``."""
    return len(text) > budget


class AnswerField(BaseModel):
    """One open question to answer.

    Attributes:
        label: The field's label, as the field list words it; it names the answer.
        char_budget: The most characters its answer should hold.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    char_budget: int = Field(gt=0)


def open_questions(target: AtsTarget) -> tuple[AnswerField, ...]:
    """The open-question fields of ``target``, in its order, each label once."""
    seen: set[str] = set()
    fields: list[AnswerField] = []
    for field in target.fields:
        if field.kind is FieldKind.OPEN_QUESTION and field.label not in seen:
            seen.add(field.label)
            fields.append(AnswerField(label=field.label, char_budget=field.char_budget))
    return tuple(fields)


class AnswerProfile(BaseModel):
    """What Bruno stated about the role he looks for, for the drafter's ``<profile>`` block.

    Attributes:
        locations: The places he would work in.
        work_arrangements: ``onsite``, ``hybrid`` and ``remote``, as he stated them.
        seniority: The level he targets; empty before his criteria are stated.
        sectors: The sectors he prefers.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    locations: tuple[str, ...] = ()
    work_arrangements: tuple[str, ...] = ()
    seniority: str = ""
    sectors: tuple[str, ...] = ()


class AnswerInputs(BaseModel):
    """Everything a draft depends on, hashed into the run key (AD-8).

    Attributes:
        offer_id: The Offer.
        title: Its title.
        company: Its company.
        description: Its full text.
        target_language: ``en`` or ``fr``: the language of its adapted CV.
        fields: The open questions, in the field list's order.
        cv_document: The current adapted CV.
        profile: Bruno's stated criteria.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer_id: UUID
    title: str
    company: str
    description: str
    target_language: AnswerLanguage
    fields: tuple[AnswerField, ...]
    cv_document: CvDocument
    profile: AnswerProfile = AnswerProfile()

    def input_hash(self) -> str:
        """The short hash of the canonical JSON (sorted keys, no whitespace)."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return short_hash(canonical)


def run_key(offer_id: UUID, input_hash: str, config: str) -> str:
    """``short_hash("answers" | offer_id | input_hash | config_version)`` (AD-8)."""
    return stage_run_key(STAGE, offer_id, input_hash, config)


def scoped_run_key(cache_key: str, scope: str, subset_hash: str, base: str | None) -> str:
    """The run key of an answers-only run (story 9.2): its scope and its subset are in it.

    ``short_hash(cache_key | scope | subset_hash | base)``: the full inputs' key, the scope, the
    hash of the inputs restricted to the questions drafted, and the run key of the draft it
    builds on (``-`` without one), so two runs that draft other questions never share a key.
    """
    return short_hash(KEY_SEPARATOR.join((cache_key, scope, subset_hash, base or "-")))


class DraftOutputAnswer(BaseModel):
    """One answer as the model writes it.

    Attributes:
        field: The label of the field it answers, exactly as given.
        text: The answer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str = Field(description="The field's label, exactly as the <fields> block gives it.")
    text: str = Field(description="The answer, in the target language, within the budget.")


class DraftOutput(BaseModel):
    """What one ``ANSWER_DRAFTER`` call answers: one answer per field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    answers: tuple[DraftOutputAnswer, ...] = Field(
        description="One answer per field of the <fields> block, in its order."
    )


class DraftedAnswer(BaseModel):
    """One gated answer, stored with its flags.

    Attributes:
        field: The label of the field it answers.
        text: The answer.
        char_budget: The field's budget.
        over_budget: ``text`` holds more code points than ``char_budget``.
        tone_violations: The tone rules it breaks; empty when it passed.
        language_mismatch: The language it was detected in, when that is not the target;
            ``None`` when it is the target or undetermined.
        invented_claims: The experience sentences that restate no fact of the CV.
        claim_check: ``passed`` or ``flagged`` (it invents a claim); ``None`` when it was not
            checked: stored before the check existed, or its extractor call failed.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str = Field(min_length=1)
    text: str
    char_budget: int = Field(gt=0)
    over_budget: bool = False
    tone_violations: tuple[ToneViolation, ...] = ()
    language_mismatch: AnswerLanguage | None = None
    invented_claims: tuple[InventedClaim, ...] = ()
    claim_check: ClaimCheck | None = None

    @property
    def flagged(self) -> bool:
        """Whether a retrying gate failed: tone, language or claims; the budget never retries."""
        return (
            bool(self.tone_violations)
            or self.language_mismatch is not None
            or self.claim_check == "flagged"
        )

    @property
    def flag_count(self) -> int:
        """How many tone violations, language mismatches and invented claims it carries."""
        return (
            len(self.tone_violations)
            + (self.language_mismatch is not None)
            + len(self.invented_claims)
        )


class NewAnswerDraft(BaseModel):
    """One drafting run's answers, before the store dates them.

    Attributes:
        run_key: This run's key; unique.
        cache_key: The key of its inputs and configuration: equal to ``run_key`` except for a
            forced re-run of inputs already drafted.
        offer_id: The Offer.
        target_language: The language the answers should be written in.
        prompt_version: The short hash of the prompt text.
        answers: One per open question, in the field list's order.
        drafted: The labels this run drafted (story 9.2: an answers-only run drafts some and
            keeps the others as they were); ``None`` when it drafted every answer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_key: str = Field(pattern=_KEY_PATTERN)
    cache_key: str = Field(pattern=_KEY_PATTERN)
    offer_id: UUID
    target_language: AnswerLanguage
    prompt_version: str
    answers: tuple[DraftedAnswer, ...] = ()
    drafted: tuple[str, ...] | None = None

    def drafted_here(self, answer: DraftedAnswer) -> bool:
        """Whether this run drafted ``answer`` (else it was kept from an earlier draft)."""
        return self.drafted is None or answer.field in self.drafted

    @property
    def flagged_count(self) -> int:
        """How many answers carry a tone, language or claim flag."""
        return sum(answer.flagged for answer in self.answers)


class AnswerDraft(NewAnswerDraft):
    """A stored drafting run.

    Attributes:
        created_at: UTC ISO-8601 with a trailing ``Z``.
    """

    created_at: str


class AnswerEdit(BaseModel):
    """Bruno's own text for one field, stored against the Application.

    Attributes:
        application_id: The Application.
        field: The label of the field.
        text: His text.
        updated_at: When it was last written; UTC ISO-8601 with a trailing ``Z``.
        char_budget: The question's budget when he wrote it (story 9.2), so a budget changed
            after the edit flags it; ``None`` for an edit stored before it was recorded.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    application_id: UUID
    field: str = Field(min_length=1)
    text: str = Field(max_length=MAX_EDIT_LENGTH)
    updated_at: str
    char_budget: int | None = Field(default=None, gt=0)


class AnswerView(BaseModel):
    """One open question as the Offer detail answers it: the draft merged with Bruno's edit.

    Attributes:
        field: The field's label.
        char_budget: Its budget; for a field no longer asked, the draft's, else
            :data:`MAX_EDIT_LENGTH`.
        draft: The drafted answer; ``None`` when no draft answers this field.
        edited: Whether Bruno's own text stands in for the draft.
        text: The text to paste: the edit when there is one, else the draft, else ``""``.
        over_budget: ``text`` holds more code points than ``char_budget``.
        tone_violations: The tone rules ``text`` breaks.
        language_mismatch: The language ``text`` was detected in, when it is not the draft's
            target language (else the current one); ``None`` when it is, or undetermined.
        draft_changed: An edit exists and the draft was regenerated after it.
        invented_claims: The draft's invented claims, while the draft is the text shown; empty
            for an edit.
        claim_check: The draft's claim check while the draft is the text shown (``None`` when
            it was not checked); ``None`` for an edit, which is never checked.
        asked: Whether the field is one of the Offer's current open questions; an edit of a
            field no longer asked is still shown, after the asked ones, so it can be cleared.
        stale: The draft was made for another target language or another list of open
            questions than the Offer's current ones.
        question_changed: Bruno's edit answers a question that changed after he wrote it
            (story 9.2): it is stored under an earlier label of the question, or the
            question's budget is not the one recorded with the edit. His text is kept, flagged
            ``question modifiée`` until he writes it again. Always false without an edit.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str
    char_budget: int
    draft: str | None = None
    edited: bool = False
    text: str = ""
    over_budget: bool = False
    tone_violations: tuple[ToneViolation, ...] = ()
    language_mismatch: AnswerLanguage | None = None
    draft_changed: bool = False
    invented_claims: tuple[InventedClaim, ...] = ()
    claim_check: ClaimCheck | None = None
    asked: bool = True
    stale: bool = False
    question_changed: bool = False


def _mismatch(text: str, target: AnswerLanguage | None) -> AnswerLanguage | None:
    detected = detect((text,)) if target is not None and text else None
    return detected if detected is not None and detected != target else None


def _view(
    field: AnswerField,
    drafted: DraftedAnswer | None,
    edit: AnswerEdit | None,
    *,
    drafted_at: str | None,
    target: AnswerLanguage | None,
    asked: bool = True,
    stale: bool = False,
    moved: bool = False,
) -> AnswerView:
    text = edit.text if edit is not None else (drafted.text if drafted is not None else "")
    changed = edit is not None and drafted_at is not None and drafted_at > edit.updated_at
    shown = drafted if edit is None else None
    return AnswerView(
        field=field.label,
        char_budget=field.char_budget,
        draft=None if drafted is None else drafted.text,
        edited=edit is not None,
        text=text,
        over_budget=is_over_budget(text, field.char_budget),
        tone_violations=check_text(text).violations,
        language_mismatch=_mismatch(text, target),
        draft_changed=changed,
        invented_claims=() if shown is None else shown.invented_claims,
        claim_check=None if shown is None else shown.claim_check,
        asked=asked,
        stale=stale,
        question_changed=_question_changed(field, drafted, edit, moved=moved),
    )


def _question_changed(
    field: AnswerField, drafted: DraftedAnswer | None, edit: AnswerEdit | None, *, moved: bool
) -> bool:
    """Whether ``edit`` answers a question that changed after it was written (story 9.2).

    It did when it is stored under an earlier label of the question (``moved``), or when the
    question's budget is not the one recorded with the edit. An edit stored before budgets were
    recorded is compared with the draft shown beside it instead.
    """
    if edit is None:
        return False
    if moved:
        return True
    if edit.char_budget is not None:
        return edit.char_budget != field.char_budget
    return drafted is not None and drafted.char_budget != field.char_budget


def shows_stale_draft(view: AnswerView) -> bool:
    """Whether ``view`` is an asked answer showing a stale draft (``answers_stale``).

    An edit is never stale, a blank one included: an edit, even blank, is Bruno's choice.
    """
    return view.asked and view.stale and not view.edited


def answers_stale(
    views: Iterable[AnswerView], draft: AnswerDraft | None, current_key: Callable[[], str | None]
) -> bool:
    """The one ``answers_stale`` rule, for Copy Package, the pre-fill and the Brief (story 9.2).

    Stale when an asked, unedited answer shows a stale draft (:func:`shows_stale_draft`), or
    when an asked answer is unedited and the draft's cache key is not the one a fresh answers
    run would get now (``current_key``, read only then; ``None`` when it cannot be known): the
    draft was written for another adaptation.
    """
    shown = tuple(views)
    if any(shows_stale_draft(view) for view in shown):
        return True
    if draft is None or not any(view.asked and not view.edited for view in shown):
        return False
    key = current_key()
    return key is not None and draft.cache_key != key


def needs_drafting(
    views: Iterable[AnswerView] | None,
    draft: AnswerDraft | None,
    questions: Iterable[AnswerField],
    current_key: Callable[[], str | None],
) -> bool:
    """Whether an open question lacks a current draft, so a fill must wait (story 9.5).

    It does when the shared :func:`answers_stale` rule says so (a new or changed question,
    another language, another adaptation), or when an asked, unedited question shows no draft
    at all (none was ever drafted for it). An edit, even blank, is Bruno's answer.

    Args:
        views: The merged views of the current questions; ``None`` before any draft or edit.
        draft: The Offer's latest draft, or ``None``.
        questions: The Offer's current open questions.
        current_key: As :func:`answers_stale`.
    """
    if not tuple(questions):
        return False
    if views is None:
        return True
    shown = tuple(views)
    if answers_stale(shown, draft, current_key):
        return True
    return any(view.asked and not view.edited and view.draft is None for view in shown)


def is_stale(
    draft: AnswerDraft, fields: Iterable[AnswerField], language: AnswerLanguage | None
) -> bool:
    """Whether ``draft`` was made for another target language or other open questions.

    Other questions include the same labels with other budgets (story 6.4: a form's
    ``maxlength`` read after the draft), as the answers stage's run key counts them.
    """
    drafted = [(answer.field, answer.char_budget) for answer in draft.answers]
    other_language = language is not None and draft.target_language != language
    return other_language or drafted != [(field.label, field.char_budget) for field in fields]


def _renamed[T](by_label: Mapping[str, T], aliases: Mapping[str, str]) -> dict[str, T]:
    """``by_label`` keyed by current labels.

    An earlier label moves to its alias, unless the current label holds a value of its own.
    """
    current = dict(by_label)
    for earlier, now in aliases.items():
        if earlier in current and now not in by_label:
            current[now] = current.pop(earlier)
    return current


def merge(
    fields: Iterable[AnswerField],
    draft: AnswerDraft | None,
    edits: Iterable[AnswerEdit],
    *,
    language: AnswerLanguage | None = None,
    aliases: Mapping[str, str] | None = None,
) -> tuple[AnswerView, ...] | None:
    """The views of ``fields``: each draft answer merged with Bruno's edit of the same field.

    Args:
        fields: The Offer's current open questions, in order.
        draft: The Offer's latest draft, or ``None`` before the first.
        edits: Bruno's edits of the Offer's Application.
        language: The Offer's current target language, from its Score; ``None`` when unscored.
        aliases: Earlier labels of the current questions, by the form control they name
            (story 6.4: a re-read moved a label); a draft answer or an edit stored under an
            earlier label is shown under the current one. The draft is still stale.

    Returns:
        One view per field, in order, then one per edit of a field no longer asked (by
        label); empty without an open question or edit; ``None`` when there is neither a
        draft nor an edit yet.
    """
    wanted = tuple(fields)
    renamed = aliases or {}
    own = {edit.field: edit for edit in edits}
    by_field = _renamed(own, renamed)
    moved = {label for label, edit in by_field.items() if edit.field != label}
    if not wanted and not by_field:
        return ()
    if draft is None and not by_field:
        return None
    drafted = {} if draft is None else _renamed({a.field: a for a in draft.answers}, renamed)
    drafted_at = None if draft is None else draft.created_at
    target = language if draft is None else draft.target_language
    stale = draft is not None and is_stale(draft, wanted, language)
    asked = tuple(
        _view(
            field,
            drafted.get(field.label),
            by_field.get(field.label),
            drafted_at=drafted_at if field.label in drafted else None,
            target=target,
            stale=stale,
            moved=field.label in moved,
        )
        for field in wanted
    )
    labels = {field.label for field in wanted}
    gone = tuple(
        _view(
            AnswerField(
                label=label,
                char_budget=drafted[label].char_budget if label in drafted else MAX_EDIT_LENGTH,
            ),
            drafted.get(label),
            by_field[label],
            drafted_at=drafted_at if label in drafted else None,
            target=target,
            asked=False,
            stale=stale,
        )
        for label in sorted(by_field)
        if label not in labels
    )
    return asked + gone
