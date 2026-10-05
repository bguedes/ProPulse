"""An observed form turned into a field list, deterministically and with no model (story 6.4).

:func:`observed_target` reads the controls :class:`~propulse.domain.driver.ObservedForm` holds,
in document order, and answers an :class:`~propulse.domain.ats.AtsTarget` whose ``source`` and
every field's ``confidence`` are ``observed`` (AD-7, AD-19). No model infers a field or its kind
(the rule of :mod:`propulse.domain.ats`); the word lists are :mod:`propulse.domain.field_words`.

- **Labels**: whitespace collapsed, a trailing required marker (``*``, ``(required)``,
  ``(obligatoire)``) stripped, capped. An empty label is ``Unlabelled field N``, ``uncertain``,
  and never drafted (``fact``, ``choice`` or ``file``). Duplicates get `` (2)``, `` (3)``... in
  document order, so an answer edit keyed by label stays unique.
- **Groups**: a radio or checkbox group (one ``name``, or for unnamed radios one legend or
  radio group) is one ``choice`` field, named by its group label. A radio group without one is
  ``Unlabelled choice: <options>``, ``uncertain``; a lone checkbox keeps its own label.
- **Kinds**, in this order:

  1. a file control is ``file``: it takes the CV when its label names a CV word, or when it is
     the form's only file control, never when it names a cover letter or a motivation;
  2. a select, a radio or checkbox group, or a custom combobox, listbox, radio, checkbox or
     switch is ``choice``; a custom textbox or editable element is ``open_question``, or
     ``fact`` when its label names a short fact;
  3. a whole label in the synonym table is ``identity``, ``contact`` or ``link`` with its slot;
  4. an ``email`` or ``tel`` input is ``contact`` with its slot, unless its label names another
     person or role (a referrer, a manager, an emergency contact): then ``fact``, no slot;
  5. a ``url`` input, or a non-text-area control whose label names LinkedIn, GitHub, a website
     or a portfolio and is not a question, is ``link`` (with the LinkedIn slot when it names
     LinkedIn);
  6. a text area is ``open_question``, and so is a text input whose label reads as a question;
  7. anything else is ``fact``. Password controls are dropped.

- **Budgets**: a positive ``maxlength``, at most :data:`~propulse.domain.answers.MAX_EDIT_LENGTH`
  (``budget_observed``), else the kind's default from :mod:`propulse.domain.ats`.

:func:`stored_form` is what is kept of a read: the controls with their label, kind, flags,
group and reference; no submit control, remedy, wall marker or page URL.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Final

from propulse.domain.answers import MAX_EDIT_LENGTH
from propulse.domain.ats import (
    CHOICE_BUDGET,
    CONTACT_BUDGET,
    FACT_BUDGET,
    FILE_BUDGET,
    LINK_BUDGET,
    LONG_ANSWER_BUDGET,
    NAME_BUDGET,
    SHORT_ANSWER_BUDGET,
    AtsTarget,
    AtsType,
    Confidence,
    ExpectedField,
    FieldKind,
    ValueSlot,
)
from propulse.domain.driver import (
    MAX_LABEL_LENGTH,
    ControlKind,
    ObservedControl,
    ObservedForm,
    WidgetRole,
)
from propulse.domain.field_words import (
    COVER_WORDS,
    CV_SYNONYMS,
    CV_WORDS,
    FACT_WORDS,
    LINK_WORDS,
    LINKEDIN_WORD,
    OPENERS,
    OTHER_PERSON_WORDS,
    SLOT_OF,
    names_any,
    normalised,
)

UNLABELLED: Final = "Unlabelled field {number}"
UNLABELLED_CHOICE: Final = "Unlabelled choice: {options}"
GROUP_JOINER: Final = " / "
DUPLICATE_SUFFIX: Final = " ({number})"
_SPACES: Final = re.compile(r"\s+")
_REQUIRED_MARKER: Final = re.compile(r"\s*(?:\*|\((?:required|obligatoire)\))\s*$", re.IGNORECASE)

_BUDGETS: Final = {
    FieldKind.IDENTITY: NAME_BUDGET,
    FieldKind.CONTACT: CONTACT_BUDGET,
    FieldKind.LINK: LINK_BUDGET,
    FieldKind.FILE: FILE_BUDGET,
    FieldKind.CHOICE: CHOICE_BUDGET,
    FieldKind.FACT: FACT_BUDGET,
}
_GROUPED: Final = frozenset({ControlKind.RADIO, ControlKind.CHECKBOX})
_TEXT_WIDGETS: Final = frozenset({WidgetRole.TEXTBOX, WidgetRole.EDITABLE})
_SLOT_BY_KIND: Final = {ControlKind.EMAIL: ValueSlot.EMAIL, ControlKind.TEL: ValueSlot.PHONE}
_CV_LABELS: Final = frozenset(normalised(label) for label in CV_SYNONYMS)


def clean_label(label: str) -> str:
    """``label`` with its whitespace collapsed and a trailing required marker stripped, capped."""
    text = _SPACES.sub(" ", label).strip()
    while (stripped := _REQUIRED_MARKER.sub("", text)) != text:
        text = stripped
    return text.strip()[:MAX_LABEL_LENGTH]


def is_question(label: str) -> bool:
    """Whether ``label`` reads as a question: it ends with ``?`` or starts with an opener."""
    if label.rstrip().endswith("?"):
        return True
    words = normalised(label)
    return any(words == opener or words.startswith(opener + " ") for opener in OPENERS)


def _is_radio(control: ObservedControl) -> bool:
    return control.kind is ControlKind.RADIO or control.widget is WidgetRole.RADIO


def _is_text_widget(control: ObservedControl) -> bool:
    return control.kind is ControlKind.CUSTOM and control.widget in _TEXT_WIDGETS


def _is_choice(control: ObservedControl) -> bool:
    if control.kind in _GROUPED or control.kind is ControlKind.SELECT:
        return True
    return control.kind is ControlKind.CUSTOM and not _is_text_widget(control)


@dataclass(frozen=True)
class _Item:
    """One field to be.

    Its controls (several for a group), its label, and whether the label is only a stand-in
    (an unnamed choice).
    """

    controls: tuple[ObservedControl, ...]
    label: str
    unsure: bool = False

    @property
    def first(self) -> ObservedControl:
        return self.controls[0]


def _group_key(control: ObservedControl) -> tuple[str, str] | None:
    """The key a radio or checkbox shares with its group; ``None`` for a control alone."""
    if not (control.kind in _GROUPED or control.widget is WidgetRole.RADIO):
        return None
    if control.group:
        return ("name", f"{control.kind.value}:{control.group}")
    if _is_radio(control) and control.group_label:
        return ("label", control.group_label)
    return None


def _options(controls: Sequence[ObservedControl]) -> str:
    labels = dict.fromkeys(clean_label(control.label) for control in controls)
    return GROUP_JOINER.join(label for label in labels if label)


def _group_item(members: Sequence[ObservedControl]) -> _Item:
    first = members[0]
    if len(members) == 1 and not _is_radio(first):
        return _Item(tuple(members), clean_label(first.label))
    named = clean_label(first.group_label or "")
    if named:
        return _Item(tuple(members), named)
    options = _options(members)
    if not _is_radio(first) or not options:
        return _Item(tuple(members), options)
    return _Item(tuple(members), UNLABELLED_CHOICE.format(options=options), unsure=True)


def _items(controls: Sequence[ObservedControl]) -> Iterator[_Item]:
    """The controls as fields to be, in document order: a radio or checkbox group is one."""
    groups: dict[tuple[str, str], list[ObservedControl]] = {}
    for control in controls:
        key = _group_key(control)
        if key is not None:
            groups.setdefault(key, []).append(control)
    seen: set[tuple[str, str]] = set()
    for control in controls:
        if control.kind is ControlKind.PASSWORD:
            continue
        key = _group_key(control)
        if key is None:
            if _is_radio(control):
                yield _group_item((control,))
            else:
                yield _Item((control,), clean_label(control.label))
        elif key not in seen:
            seen.add(key)
            yield _group_item(groups[key])


def _unlabelled_kind(control: ObservedControl) -> FieldKind:
    if control.kind is ControlKind.FILE:
        return FieldKind.FILE
    if _is_choice(control):
        return FieldKind.CHOICE
    return FieldKind.FACT


@dataclass(frozen=True)
class _Kind:
    kind: FieldKind
    slot: ValueSlot | None = None


def _file_kind(label: str, only_file: bool) -> _Kind:
    if names_any(label, COVER_WORDS):
        return _Kind(FieldKind.FILE)
    cv = normalised(label) in _CV_LABELS or names_any(label, CV_WORDS) or only_file
    return _Kind(FieldKind.FILE, ValueSlot.CV_FILE if cv else None)


def _link_kind(control: ObservedControl, label: str) -> _Kind | None:
    named = control.kind is not ControlKind.TEXTAREA and not is_question(label)
    if control.kind is not ControlKind.URL and not (named and names_any(label, LINK_WORDS)):
        return None
    return _Kind(FieldKind.LINK, ValueSlot.LINKEDIN if names_any(label, LINKEDIN_WORD) else None)


def _kind(control: ObservedControl, label: str, *, only_file: bool) -> _Kind:
    """The kind and slot of a labelled field, by the rules of the module docstring."""
    if control.kind is ControlKind.FILE:
        return _file_kind(label, only_file)
    if _is_text_widget(control):
        return _Kind(FieldKind.FACT if names_any(label, FACT_WORDS) else FieldKind.OPEN_QUESTION)
    if _is_choice(control):
        return _Kind(FieldKind.CHOICE)
    synonym = SLOT_OF.get(normalised(label))
    if synonym is not None:
        return _Kind(synonym[1], synonym[0])
    if control.kind in _SLOT_BY_KIND:
        if names_any(label, OTHER_PERSON_WORDS):
            return _Kind(FieldKind.FACT)
        return _Kind(FieldKind.CONTACT, _SLOT_BY_KIND[control.kind])
    link = _link_kind(control, label)
    if link is not None:
        return link
    if control.kind is ControlKind.TEXTAREA:
        return _Kind(FieldKind.OPEN_QUESTION)
    if control.kind is ControlKind.TEXT and is_question(label):
        return _Kind(FieldKind.OPEN_QUESTION)
    return _Kind(FieldKind.FACT)


def _budget(control: ObservedControl, kind: FieldKind) -> tuple[int, bool]:
    """The field's budget, and whether it is the form's own ``maxlength``."""
    if control.maxlength is not None and control.maxlength > 0:
        return min(control.maxlength, MAX_EDIT_LENGTH), True
    if kind is FieldKind.OPEN_QUESTION:
        long = control.kind is ControlKind.TEXTAREA or _is_text_widget(control)
        return (LONG_ANSWER_BUDGET if long else SHORT_ANSWER_BUDGET), False
    return _BUDGETS[kind], False


def _unique(labels: Sequence[str]) -> list[str]:
    """``labels`` with each repeat suffixed `` (2)``, `` (3)``..., in order, all distinct."""
    taken: set[str] = set()
    unique: list[str] = []
    for label in labels:
        candidate, number = label, 1
        while candidate in taken:
            number += 1
            suffix = DUPLICATE_SUFFIX.format(number=number)
            candidate = label[: MAX_LABEL_LENGTH - len(suffix)] + suffix
        taken.add(candidate)
        unique.append(candidate)
    return unique


def _field(item: _Item, label: str, unlabelled: bool, *, only_file: bool) -> ExpectedField:
    control = item.first
    if unlabelled:
        kind = _Kind(_unlabelled_kind(control))
    elif item.unsure:
        kind = _Kind(FieldKind.CHOICE)
    else:
        kind = _kind(control, item.label, only_file=only_file)
    budget, observed = _budget(control, kind.kind)
    return ExpectedField(
        label=label,
        kind=kind.kind,
        char_budget=budget,
        confidence=Confidence.OBSERVED,
        uncertain=unlabelled or item.unsure,
        required=any(member.required for member in item.controls),
        reference=control.reference,
        slot=kind.slot,
        budget_observed=observed,
    )


def observed_target(form: ObservedForm, ats: AtsType, observed_at: str) -> AtsTarget:
    """The observed field list of ``form``.

    Args:
        form: An ``ok`` read: its controls in document order.
        ats: The ATS the form's key names.
        observed_at: When it was read, ISO-8601 UTC with a trailing ``Z``.

    Returns:
        The target, ``observed`` throughout; its fields may be empty (nothing is stored then).
    """
    items = list(_items(form.controls))
    only_file = sum(control.kind is ControlKind.FILE for control in form.controls) == 1
    labels: list[str] = []
    unlabelled: list[bool] = []
    for item in items:
        empty = not item.label
        unlabelled.append(empty)
        labels.append(UNLABELLED.format(number=sum(unlabelled)) if empty else item.label)
    fields = tuple(
        _field(item, label, empty, only_file=only_file)
        for item, label, empty in zip(items, _unique(labels), unlabelled, strict=True)
    )
    return AtsTarget(
        ats=ats,
        recognised=True,
        source=Confidence.OBSERVED,
        fields=fields,
        observed_host=form.host,
        observed_at=observed_at,
    )


def stored_form(form: ObservedForm) -> ObservedForm:
    """What is kept of a read: its host, status and controls, nothing else (story 6.4)."""
    return ObservedForm(
        host=form.host,
        status=form.status,
        controls=form.controls,
        controls_truncated=form.controls_truncated,
    )
