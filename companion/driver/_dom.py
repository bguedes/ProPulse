"""Read-only DOM access: controls, their labels and references, and the submit-like controls.

Only locators, ``get_attribute``, ``inner_text``, ``is_visible`` and ``wait_for`` are used here;
no script is run in the page. Submit-like controls are, per AD-30 and story 6.1: a ``<button>``
with no type, ``type=submit`` or an unknown type; an ``<input type=submit|image>``; an
``<input type=button|reset>``, any button, ``role=button``, ``role=link`` or ``<a>`` whose name
matches the closed submit-word list; and each ``<form>``'s ``action`` target, recorded and never
requested. Each list stops at :data:`~propulse.domain.driver.MAX_CONTROLS` and says so.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page

from companion.driver._refs import (
    BY_ID,
    BY_NAME,
    BY_POSITION,
    CATEGORY_SELECTORS,
    CUSTOM,
    CUSTOM_SELECTOR,
    INPUT,
    SELECT,
    TEXTAREA,
    ControlRef,
    attribute_selector,
    css_string,
    decode,
    encode,
)
from companion.driver._scope import application_scope
from propulse.domain.driver import (
    MAX_CONTROLS,
    MAX_LABEL_LENGTH,
    MAX_REFERENCE_LENGTH,
    ControlKind,
    ObservedControl,
    SubmitControl,
    SubmitKind,
    WidgetRole,
)

ACTION_TIMEOUT_MS: Final = 5_000
"""How long one read or one set may wait on its element."""
RENDER_WAIT_MS: Final = 3_000
"""How long a read waits for a client-rendered form when the loaded page shows no control."""

SUBMIT_WORDS: Final = re.compile(
    r"\b(?:submit|apply|send|envoyer|postuler|candidater|valider)\b", re.IGNORECASE
)
"""The closed submit-word list a button or link name is matched against."""

SUBMIT_INPUT_TYPES: Final = frozenset({"submit", "image"})
PLAIN_BUTTON_INPUT_TYPES: Final = frozenset({"button", "reset"})
BUTTON_INPUT_TYPES: Final = SUBMIT_INPUT_TYPES | PLAIN_BUTTON_INPUT_TYPES
NON_SUBMIT_BUTTON_TYPES: Final = frozenset({"button", "reset"})
SKIPPED_INPUT_TYPES: Final = frozenset({"hidden"}) | BUTTON_INPUT_TYPES
CHOICE_TYPES: Final = frozenset({"radio", "checkbox"})
NATIVE_ROLES: Final = frozenset({"textbox", "searchbox", "radio", "checkbox"})
ACTION_ROLES: Final = frozenset({"button", "link"})
CREDENTIAL_AUTOCOMPLETE: Final = frozenset(
    {"username", "current-password", "new-password", "one-time-code", "webauthn"}
)
"""``autocomplete`` tokens that make a field a credential, compared token by token."""

INPUT_KINDS: Final = {
    "text": ControlKind.TEXT,
    "search": ControlKind.TEXT,
    "email": ControlKind.EMAIL,
    "tel": ControlKind.TEL,
    "url": ControlKind.URL,
    "number": ControlKind.NUMBER,
    "date": ControlKind.DATE,
    "datetime-local": ControlKind.DATE,
    "month": ControlKind.DATE,
    "week": ControlKind.DATE,
    "time": ControlKind.DATE,
    "file": ControlKind.FILE,
    "radio": ControlKind.RADIO,
    "checkbox": ControlKind.CHECKBOX,
    "password": ControlKind.PASSWORD,
}

NAMED_SELECTOR: Final = "[role=button]:not(button):not(input), [role=link]:not(input), a"
ANY_CONTROL: Final = f"input, select, textarea, {CUSTOM_SELECTOR}"
FRAME_FORM_SELECTOR: Final = "input, select, textarea, button, form, [role=button]"
"""Anything form-like inside a child frame: such a page is reported ``form_in_frame``."""
WRAPPING_LABEL: Final = "xpath=ancestor::label[1]"
GROUP_LEGEND: Final = "xpath=ancestor::fieldset[1]/legend[1]"
ROLE_GROUP: Final = "xpath=ancestor::*[@role='radiogroup' or @role='group'][1]"
"""The nearest enclosing ARIA radio group or group: a radio or checkbox's group name (6.4)."""
PRECEDING_QUESTION: Final = (
    "xpath=preceding::*[self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6"
    " or self::p or (self::label and not(@for) and not(.//input) and not(.//select)"
    " and not(.//textarea))][1]"
)
"""The nearest heading, paragraph or standalone label before a radio: its question (6.4)."""
LABEL_NESTED: Final = "select, textarea, option, button, [contenteditable]"
"""What a label may wrap whose text is not label text: option texts, values, editable text."""
MAX_NESTED: Final = 50
WIDGET_ROLES: Final = {
    "textbox": WidgetRole.TEXTBOX,
    "combobox": WidgetRole.COMBOBOX,
    "listbox": WidgetRole.LISTBOX,
    "radio": WidgetRole.RADIO,
    "checkbox": WidgetRole.CHECKBOX,
    "switch": WidgetRole.SWITCH,
}
CATEGORY_ORDER: Final = (INPUT, TEXTAREA, SELECT, CUSTOM)
DOCUMENT_ORDER: Final = ", ".join(CATEGORY_SELECTORS[tag] for tag in CATEGORY_ORDER)
"""Every control of every category, in one pass: the page answers them in document order."""
SELF_CUSTOM: Final = (
    "xpath=self::*[(@role='combobox' and not(self::input) and not(self::select))"
    " or (@role='listbox' and not(self::select))"
    " or (@role='textbox' and not(self::input) and not(self::textarea))"
    " or (@role='radio' and not(self::input)) or (@role='checkbox' and not(self::input))"
    " or (@role='switch' and not(self::input)) or @contenteditable]"
)
"""The element itself matching ``CUSTOM_SELECTOR``, written as XPath (no script is run)."""
SELF_OF: Final = {
    INPUT: "xpath=self::input",
    TEXTAREA: "xpath=self::textarea",
    SELECT: "xpath=self::select",
    CUSTOM: SELF_CUSTOM,
}
"""Whether an element belongs to a category: one locator count, read-only."""
ACTION_ANCESTOR: Final = (
    "xpath=ancestor::*[self::button or self::a or @role='button' or @role='link']"
)
"""An enclosing button or link: a radio or checkbox inside one is not a plain choice."""
INLINE_HANDLER: Final = "xpath=ancestor-or-self::*[@*[starts-with(name(), 'on')]]"
"""The element or an ancestor carrying an inline ``on*`` handler."""
OWN_INLINE_HANDLER: Final = "xpath=self::*[@*[starts-with(name(), 'on')]]"
"""The element itself carrying an inline ``on*`` handler (a ``form=``-linked form)."""
IN_DOCUMENT: Final = "xpath=ancestor::html"
"""XPath stops at a shadow root: an element with no ``html`` ancestor lives in one."""

_SPACES: Final = re.compile(r"\s+")
_NO_ACTION: Final = "(this page)"


class DeadlineError(Exception):
    """The operation's deadline passed; the walk stops where it is."""


@dataclass(frozen=True)
class Budget:
    """The operation's deadline, checked between steps."""

    deadline: float
    clock: Callable[[], float]

    def guard(self) -> None:
        """Raise :class:`DeadlineError` once the deadline has passed."""
        if self.clock() >= self.deadline:
            raise DeadlineError


@dataclass(frozen=True)
class SubmitSurvey:
    """Every submit-like control found, up to the cap, and whether the cap cut the list."""

    controls: tuple[SubmitControl, ...]
    truncated: bool


@dataclass(frozen=True)
class ControlSurvey:
    """Every form control found, up to the cap, and whether the cap cut the list."""

    controls: tuple[ObservedControl, ...]
    truncated: bool


def attribute(element: Locator, name: str) -> str | None:
    """The attribute ``name`` of ``element``, stripped, or ``None`` when absent."""
    value = element.get_attribute(name, timeout=ACTION_TIMEOUT_MS)
    return None if value is None else value.strip()


def accept_of(element: Locator) -> str | None:
    """A file input's ``accept`` attribute, whitespace collapsed and capped; ``None`` if absent."""
    value = attribute(element, "accept")
    if value is None:
        return None
    return _SPACES.sub(" ", value).strip()[:MAX_LABEL_LENGTH] or None


def lowered(element: Locator, name: str) -> str | None:
    """The attribute ``name`` of ``element``, stripped and lower-cased, or ``None``."""
    value = attribute(element, name)
    return None if value is None else value.lower()


def clean(text: str) -> str:
    """``text`` with its whitespace collapsed, capped to a label's length."""
    return _SPACES.sub(" ", text).strip()[:MAX_LABEL_LENGTH]


def whole_number(value: str | None) -> int | None:
    """``value`` as a non-negative whole number written in ASCII digits, else ``None``."""
    return int(value) if value is not None and value.isascii() and value.isdigit() else None


def _text_of(found: Locator) -> str:
    """The rendered text of the first element ``found`` matches, or an empty string."""
    if found.count() == 0:
        return ""
    return clean(found.nth(0).inner_text(timeout=ACTION_TIMEOUT_MS))


def _label_text(found: Locator) -> str:
    """The text of the first label ``found`` matches, without what it wraps (story 6.4).

    A select's options, a text area's text and an editable element's content are cut out, so a
    pre-filled value or an option never becomes part of a label.
    """
    if found.count() == 0:
        return ""
    label = found.nth(0)
    text = label.inner_text(timeout=ACTION_TIMEOUT_MS)
    nested = label.locator(LABEL_NESTED)
    for index in range(min(nested.count(), MAX_NESTED)):
        inner = nested.nth(index).inner_text(timeout=ACTION_TIMEOUT_MS).strip()
        at = text.rfind(inner) if inner else -1
        if at >= 0:
            text = f"{text[:at]} {text[at + len(inner) :]}"
    return clean(text)


def _by_id(identifier: str) -> str:
    return f"[id={css_string(identifier)}]"


def _own_label(page: Page, element: Locator) -> str:
    """The control's own label, from its ARIA attributes, a ``for`` label or a wrapping one."""
    aria = attribute(element, "aria-label")
    if aria:
        return clean(aria)
    labelled_by = attribute(element, "aria-labelledby")
    if labelled_by:
        joined = " ".join(_text_of(page.locator(_by_id(part))) for part in labelled_by.split())
        if joined.strip():
            return clean(joined)
    identifier = attribute(element, "id")
    if identifier:
        text = _label_text(page.locator(f"label[for={css_string(identifier)}]"))
        if text:
            return text
    wrapping = _label_text(element.locator(WRAPPING_LABEL))
    if wrapping:
        return wrapping
    for fallback in ("placeholder", "title", "name"):
        value = attribute(element, fallback)
        if value:
            return clean(value)
    return ""


def label_of(page: Page, element: Locator, *, choice: bool = False) -> str:
    """The label Bruno would read next to ``element``; a radio or checkbox names its group."""
    own = _own_label(page, element)
    if not choice:
        return own
    legend = _text_of(element.locator(GROUP_LEGEND))
    return clean(f"{legend}: {own}") if legend and own else (own or legend)


def _accessible_name(page: Page, element: Locator) -> str:
    """An element's ARIA name: its ``aria-label``, else the text its ``aria-labelledby`` names."""
    aria = attribute(element, "aria-label")
    if aria:
        return clean(aria)
    labelled_by = attribute(element, "aria-labelledby")
    if not labelled_by:
        return ""
    return clean(" ".join(_text_of(page.locator(_by_id(part))) for part in labelled_by.split()))


def group_label_of(page: Page, element: Locator, *, preceding: bool = False) -> str | None:
    """The name of a radio or checkbox's group, or ``None`` without one.

    Its ``fieldset`` legend, else the ARIA name of an enclosing ``role=radiogroup`` or
    ``role=group``; with ``preceding`` (a named native radio), else the nearest preceding
    heading, paragraph or standalone label.
    """
    legend = _text_of(element.locator(GROUP_LEGEND))
    if legend:
        return legend
    group = element.locator(ROLE_GROUP)
    if group.count() != 0:
        named = _accessible_name(page, group.nth(0))
        if named:
            return named
    if preceding:
        return _label_text(element.locator(PRECEDING_QUESTION)) or None
    return None


def widget_of(element: Locator) -> WidgetRole:
    """A custom widget's role: its ARIA role, ``editable`` for ``contenteditable``."""
    role = lowered(element, "role")
    if role is not None and role in WIDGET_ROLES:
        return WIDGET_ROLES[role]
    if attribute(element, "contenteditable") is not None:
        return WidgetRole.EDITABLE
    return WidgetRole.OTHER


def _custom_group(element: Locator) -> str | None:
    """The group of a custom radio: its ``radiogroup``'s id, when it has one."""
    group = element.locator(ROLE_GROUP)
    if group.count() == 0:
        return None
    identifier = attribute(group.nth(0), "id")
    return clean(identifier) if identifier else None


def group_of(element: Locator) -> str | None:
    """The ``name`` a radio or checkbox shares with its group, capped like a label."""
    name = attribute(element, "name")
    return clean(name) if name else None


def is_required(element: Locator) -> bool:
    """Whether ``element`` is marked required, natively or through ARIA."""
    native = attribute(element, "required") is not None
    return native or lowered(element, "aria-required") == "true"


def maxlength_of(element: Locator) -> int | None:
    """The ``maxlength`` of ``element``, when it is a whole number."""
    return whole_number(attribute(element, "maxlength"))


def input_kind(element: Locator) -> str:
    """The ``type`` of an ``<input>``, lower-cased; ``text`` when it has none."""
    return lowered(element, "type") or "text"


def control_kind(tag: str, element: Locator) -> ControlKind | None:
    """The kind a read reports for ``element``; ``None`` for an input it does not list."""
    role = lowered(element, "role")
    if tag == INPUT:
        kind_name = input_kind(element)
        if kind_name in SKIPPED_INPUT_TYPES or role in ACTION_ROLES:
            return None
        kind = INPUT_KINDS.get(kind_name, ControlKind.OTHER)
    else:
        kind = {TEXTAREA: ControlKind.TEXTAREA, SELECT: ControlKind.SELECT}.get(
            tag, ControlKind.CUSTOM
        )
    return ControlKind.CUSTOM if role is not None and role not in NATIVE_ROLES else kind


def has_inline_handler(page: Page, element: Locator) -> bool:
    """Whether ``element``, an ancestor, or the form it names carries an inline ``on*`` handler."""
    if element.locator(INLINE_HANDLER).count() != 0:
        return True
    form = attribute(element, "form")
    return bool(form) and page.locator(_by_id(form or "")).locator(OWN_INLINE_HANDLER).count() != 0


def in_shadow_root(element: Locator) -> bool:
    """Whether ``element`` lives in a shadow root, where XPath ancestors stop."""
    return element.locator(IN_DOCUMENT).count() == 0


def _unique(page: Page, tag: str, how: str, keys: tuple[str, ...]) -> str | None:
    """The reference for ``keys`` when they name exactly one element and fit, else ``None``."""
    reference = encode(tag, how, *keys)
    if len(reference) > MAX_REFERENCE_LENGTH or decode(reference) is None:
        return None
    try:
        found = page.locator(attribute_selector(tag, how, keys)).count()
    except PlaywrightError:  # a selector the engine refuses: fall back to the position
        return None
    return reference if found == 1 else None


def reference_of(page: Page, tag: str, element: Locator, position: int) -> str:
    """How ``fill_form`` finds ``element`` again: a unique id or name, else its position."""
    if tag != CUSTOM:
        identifier = attribute(element, "id")
        if identifier and (found := _unique(page, tag, BY_ID, (identifier,))):
            return found
        name = attribute(element, "name")
        if name:
            value = attribute(element, "value")
            choice = tag == INPUT and input_kind(element) in CHOICE_TYPES and value
            keys = (name, value) if choice and value else (name,)
            if found := _unique(page, tag, BY_NAME, keys):
                return found
    return encode(tag, BY_POSITION, str(position))


def resolve(page: Page, ref: ControlRef) -> Locator | None:
    """The one element ``ref`` names on ``page``, or ``None`` when it names none or several."""
    if ref.how == BY_POSITION:
        controls = page.locator(CATEGORY_SELECTORS[ref.tag])
        position = int(ref.values[0])
        return controls.nth(position) if position < controls.count() else None
    found = page.locator(attribute_selector(ref.tag, ref.how, ref.values))
    return found.nth(0) if found.count() == 1 else None


def _categories(element: Locator) -> tuple[str, ...]:
    """The categories ``element`` belongs to, in :data:`CATEGORY_ORDER` (usually one)."""
    return tuple(tag for tag in CATEGORY_ORDER if element.locator(SELF_OF[tag]).count() != 0)


def _groups(
    page: Page, kind: ControlKind, element: Locator, widget: WidgetRole | None
) -> tuple[str | None, str | None]:
    """A radio's or checkbox's group and group label; ``(None, None)`` for anything else."""
    if widget is WidgetRole.RADIO:
        return _custom_group(element), group_label_of(page, element)
    if kind not in {ControlKind.RADIO, ControlKind.CHECKBOX}:
        return None, None
    group = group_of(element)
    radio = kind is ControlKind.RADIO
    return group, group_label_of(page, element, preceding=radio and group is not None)


def _observed(page: Page, tag: str, element: Locator, position: int) -> ObservedControl | None:
    """``element`` read as a control of ``tag`` at ``position``; ``None`` when not listed."""
    kind = control_kind(tag, element)
    if kind is None:
        return None
    choice = kind in {ControlKind.RADIO, ControlKind.CHECKBOX}
    widget = widget_of(element) if kind is ControlKind.CUSTOM else None
    group, group_label = _groups(page, kind, element, widget)
    return ObservedControl(
        reference=reference_of(page, tag, element, position),
        label=label_of(page, element, choice=choice),
        kind=kind,
        required=is_required(element),
        maxlength=maxlength_of(element),
        group=group,
        group_label=group_label,
        widget=widget,
        accept=accept_of(element) if kind is ControlKind.FILE else None,
    )


def read_controls(page: Page, budget: Budget) -> ControlSurvey:
    """Every control of the application form on ``page``, in document order (story 6.4).

    One pass over the union of the category selectors; each element keeps the position it has
    among its own category's controls page-wide, so its reference is the one :func:`resolve`
    finds. An element in two categories is listed once, under the first. Only the controls of
    the application form are listed (:mod:`companion.driver._scope`).
    """
    scope = application_scope(page, DOCUMENT_ORDER)
    controls: list[ObservedControl] = []
    positions = dict.fromkeys(CATEGORY_ORDER, 0)
    found = page.locator(DOCUMENT_ORDER)
    for index in range(found.count()):
        element = found.nth(index)
        categories = _categories(element)
        places = {tag: positions[tag] for tag in categories}
        for tag in categories:
            positions[tag] += 1
        if not categories or not scope.holds(element):
            continue
        if len(controls) == MAX_CONTROLS:
            return ControlSurvey(tuple(controls), truncated=True)
        budget.guard()
        control = _observed(page, categories[0], element, places[categories[0]])
        if control is not None:
            controls.append(control)
    return ControlSurvey(tuple(controls), truncated=False)


def wait_for_a_control(page: Page) -> None:
    """Give a client-rendered form a moment to appear; return quietly either way."""
    try:
        page.locator(ANY_CONTROL).first.wait_for(state="attached", timeout=RENDER_WAIT_MS)
    except PlaywrightError:
        return


def _child_frames(frame: Frame) -> list[Frame]:
    return [nested for child in frame.child_frames for nested in (child, *_child_frames(child))]


def form_in_frame(page: Page) -> bool:
    """Whether any child frame holds a form, a form control or a button."""
    return any(
        frame.locator(FRAME_FORM_SELECTOR).count() != 0 for frame in _child_frames(page.main_frame)
    )


def name_of(element: Locator) -> str:
    """A button's or link's accessible name: its ARIA label, its text, or its value or alt."""
    aria = attribute(element, "aria-label")
    if aria:
        return clean(aria)
    text = clean(element.inner_text(timeout=ACTION_TIMEOUT_MS))
    if text:
        return text
    for fallback in ("value", "alt", "title"):
        value = attribute(element, fallback)
        if value:
            return clean(value)
    return ""


class _Collector:
    """Submit-like controls in the order found, stopping at the cap."""

    def __init__(self, budget: Budget) -> None:
        self.found: list[SubmitControl] = []
        self.truncated = False
        self._budget = budget

    def full(self) -> bool:
        self._budget.guard()
        if len(self.found) >= MAX_CONTROLS:
            self.truncated = True
        return self.truncated

    def add(self, label: str, kind: SubmitKind) -> None:
        self.found.append(SubmitControl(label=label, kind=kind))


def _buttons(page: Page, out: _Collector) -> None:
    found = page.locator("button")
    for position in range(found.count()):
        if out.full():
            return
        button = found.nth(position)
        name = name_of(button)
        if lowered(button, "type") not in NON_SUBMIT_BUTTON_TYPES or SUBMIT_WORDS.search(name):
            out.add(name, SubmitKind.BUTTON)


def _input_submit_kind(element: Locator) -> SubmitKind | None:
    kind_name = input_kind(element)
    if kind_name in SUBMIT_INPUT_TYPES:
        return SubmitKind.IMAGE if kind_name == "image" else SubmitKind.INPUT
    role = lowered(element, "role")
    if role in ACTION_ROLES:
        return SubmitKind.ROLE_BUTTON if role == "button" else SubmitKind.ROLE_LINK
    if kind_name in PLAIN_BUTTON_INPUT_TYPES and SUBMIT_WORDS.search(name_of(element)):
        return SubmitKind.INPUT_BUTTON
    return None


def _inputs(page: Page, out: _Collector) -> None:
    found = page.locator(INPUT)
    for position in range(found.count()):
        if out.full():
            return
        element = found.nth(position)
        kind = _input_submit_kind(element)
        if kind is not None:
            out.add(name_of(element), kind)


def _named(page: Page, out: _Collector) -> None:
    found = page.locator(NAMED_SELECTOR)
    for position in range(found.count()):
        if out.full():
            return
        element = found.nth(position)
        name = name_of(element)
        if not SUBMIT_WORDS.search(name):
            continue
        role = lowered(element, "role")
        kind = {"button": SubmitKind.ROLE_BUTTON, "link": SubmitKind.ROLE_LINK}.get(
            role or "", SubmitKind.LINK
        )
        out.add(name, kind)


def _form_actions(page: Page, out: _Collector) -> None:
    found = page.locator("form")
    for position in range(found.count()):
        if out.full():
            return
        action = attribute(found.nth(position), "action")
        out.add(clean(action or _NO_ACTION), SubmitKind.FORM_ACTION)


def survey_submit_controls(page: Page, budget: Budget) -> SubmitSurvey:
    """Every submit-like control on ``page``, found without touching any of them."""
    out = _Collector(budget)
    for walk in (_buttons, _inputs, _named, _form_actions):
        walk(page, out)
    return SubmitSurvey(tuple(out.found), out.truncated)
