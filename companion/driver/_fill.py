"""Setting values: ``fill``, ``select_option``, ``set_input_files``, and one audited choice helper.

``fill`` sets a value and fires the input events without a keystroke, so Enter can never
trigger implicit submission. A native radio or checkbox is set only through
:func:`_set_choice`, the one place in the driver allowed to call ``set_checked``, and only once
the target passes the plain-choice checks: an ``<input>`` whose ``type`` is exactly ``radio`` or
``checkbox``, no other role, no ``formaction``/``formmethod``/``formtarget``, and no enclosing
button or link (Bruno's decision 5, 2026-10-04).

Before anything is set, every target is checked: it must still be the control the read saw
(label and kind), live outside any shadow root, and carry no inline ``on*`` handler on itself,
an ancestor or its form. Custom widgets, credential fields and submit-like controls are declined
too: a credential is a password input now or when read, an ``autocomplete`` token for a
username, a password, a one-time code or a passkey, or a name, id or label that says password.
A file is uploaded only from inside the upload root (the export directory), as a regular
file under a size cap, reached through no symbolic link. Nothing is called on a declined target.
"""

import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page

from companion.driver._dom import (
    ACTION_ANCESTOR,
    ACTION_ROLES,
    ACTION_TIMEOUT_MS,
    BUTTON_INPUT_TYPES,
    CHOICE_TYPES,
    CREDENTIAL_AUTOCOMPLETE,
    INPUT_KINDS,
    NATIVE_ROLES,
    attribute,
    control_kind,
    has_inline_handler,
    in_shadow_root,
    input_kind,
    label_of,
    lowered,
    maxlength_of,
    resolve,
)
from companion.driver._refs import CUSTOM, INPUT, SELECT, ControlRef, decode
from propulse.domain.driver import (
    ControlKind,
    DeclinedControl,
    DeclineReason,
    FilledControl,
    FilledKind,
    FillEntry,
)

TEXT_KINDS: Final = frozenset(
    kind
    for kind, control in INPUT_KINDS.items()
    if control
    in {
        ControlKind.TEXT,
        ControlKind.EMAIL,
        ControlKind.TEL,
        ControlKind.URL,
        ControlKind.NUMBER,
        ControlKind.DATE,
    }
)
TRUE_VALUES: Final = frozenset({"true"})
FALSE_VALUES: Final = frozenset({"false"})
FORM_OVERRIDES: Final = ("formaction", "formmethod", "formtarget")
"""Attributes that would make an input change where or how its form goes."""
MAX_UPLOAD_BYTES: Final = 20 * 1024 * 1024
"""The largest file the driver uploads."""
_CLOSED: Final = "has been closed"
CREDENTIAL_WORDS: Final = re.compile(
    r"pass(?:word|wd|code)|mot[\s_-]de[\s_-]passe|kennwort", re.IGNORECASE
)
"""A name, id or label that says password: the field is a credential, whatever its type."""

type Outcome = FilledControl | DeclinedControl


class WindowClosedError(Exception):
    """Bruno closed the window while values were being set."""


@dataclass(frozen=True)
class _Target:
    """One resolved plan entry: its reference, its element and its label."""

    reference: str
    ref: ControlRef
    element: Locator
    label: str

    def declined(self, reason: DeclineReason) -> DeclinedControl:
        return DeclinedControl(reference=self.reference, label=self.label, reason=reason)

    def filled(self, kind: FilledKind, file_name: str | None = None) -> FilledControl:
        return FilledControl(
            reference=self.reference, label=self.label, kind=kind, file_name=file_name
        )


def _usable(element: Locator, *, visible: bool = True) -> bool:
    """Whether ``element`` is enabled, writable and, when ``visible``, shown."""
    if attribute(element, "disabled") is not None or attribute(element, "readonly") is not None:
        return False
    return not visible or element.is_visible(timeout=ACTION_TIMEOUT_MS)


def _choice_value(value: str) -> bool | None:
    """``true`` or ``false`` as a bool; anything else is no choice."""
    word = value.strip().lower()
    if word in TRUE_VALUES:
        return True
    return False if word in FALSE_VALUES else None


def _is_plain_choice(target: _Target) -> bool:
    """Whether the target is a plain native radio or checkbox, by what can be checked.

    It must be an ``<input>`` whose ``type`` attribute is exactly ``radio`` or ``checkbox``,
    with no ``role`` but ``radio`` or ``checkbox``, no ``formaction``, ``formmethod`` or
    ``formtarget``, and inside no button, link, ``role=button`` or ``role=link``. Inline handlers
    and shadow roots were refused before; a script attached by ``addEventListener`` cannot be
    seen, and is watched for while the fill runs.
    """
    element = target.element
    if target.ref.tag != INPUT or attribute(element, "type") not in CHOICE_TYPES:
        return False
    if attribute(element, "role") not in {None, *CHOICE_TYPES}:
        return False
    if any(attribute(element, name) is not None for name in FORM_OVERRIDES):
        return False
    return element.locator(ACTION_ANCESTOR).count() == 0


def _set_choice(target: _Target, checked: bool) -> Outcome:
    """The one audited site that sets a radio or checkbox: the checks first, then ``set_checked``.

    Nothing is called on a target that is not a plain choice; it is declined
    ``not_plain_choice``. Every call made here is returned as a ``choice``.
    """
    if not _is_plain_choice(target):
        return target.declined(DeclineReason.NOT_PLAIN_CHOICE)
    if not checked and attribute(target.element, "type") == "radio":
        return target.declined(DeclineReason.INVALID_VALUE)  # a radio is cleared by its sibling
    target.element.set_checked(checked, timeout=ACTION_TIMEOUT_MS)
    return target.filled(FilledKind.CHOICE)


def upload_path(value: str, root: Path | None) -> Path | None:
    """The file to upload for ``value``, when it is a regular file inside ``root``, else ``None``.

    The path must be absolute, reached through no symbolic link or junction, resolve inside
    ``root``, be a regular file and weigh at most :data:`MAX_UPLOAD_BYTES`.
    """
    if root is None:
        return None
    raw = Path(value)
    if not raw.is_absolute():
        return None
    try:
        if any(part.is_symlink() or part.is_junction() for part in (raw, *raw.parents)):
            return None
        resolved = raw.resolve(strict=True)
        base = root.resolve(strict=True)
        status = resolved.stat()
    except (OSError, ValueError):
        return None
    if not resolved.is_relative_to(base) or not stat.S_ISREG(status.st_mode):
        return None
    return resolved if status.st_size <= MAX_UPLOAD_BYTES else None


def _too_long(element: Locator, value: str) -> bool:
    limit = maxlength_of(element)
    return limit is not None and len(value) > limit


def _fill_input(target: _Target, value: str, upload_root: Path | None) -> Outcome:
    element = target.element
    kind = input_kind(element)
    if kind in CHOICE_TYPES:
        checked = _choice_value(value)
        if checked is None:
            return target.declined(DeclineReason.INVALID_VALUE)
        if not _usable(element, visible=False):
            return target.declined(DeclineReason.NOT_FILLABLE)
        return _set_choice(target, checked)
    if kind == "file":
        if not _usable(element, visible=False):
            return target.declined(DeclineReason.NOT_FILLABLE)
        path = upload_path(value, upload_root)
        if path is None:
            return target.declined(DeclineReason.INVALID_VALUE)
        element.set_input_files(str(path), timeout=ACTION_TIMEOUT_MS)
        return target.filled(FilledKind.FILE, file_name=path.name)
    if kind not in TEXT_KINDS or not _usable(element):
        return target.declined(DeclineReason.NOT_FILLABLE)
    if _too_long(element, value):
        return target.declined(DeclineReason.INVALID_VALUE)
    element.fill(value, timeout=ACTION_TIMEOUT_MS)
    return target.filled(FilledKind.TEXT)


def _fill_other(target: _Target, value: str) -> Outcome:
    element = target.element
    if not _usable(element):
        return target.declined(DeclineReason.NOT_FILLABLE)
    if target.ref.tag == SELECT:
        element.select_option(value, timeout=ACTION_TIMEOUT_MS)
        return target.filled(FilledKind.SELECT)
    if _too_long(element, value):
        return target.declined(DeclineReason.INVALID_VALUE)
    element.fill(value, timeout=ACTION_TIMEOUT_MS)
    return target.filled(FilledKind.TEXT)


def _unlisted(target: _Target) -> DeclineReason:
    """Why an input the read does not list is declined: submit-like, or not fillable."""
    element = target.element
    if input_kind(element) in BUTTON_INPUT_TYPES or lowered(element, "role") in ACTION_ROLES:
        return DeclineReason.ACTION_CONTROL
    return DeclineReason.NOT_FILLABLE


def _checked(page: Page, target: _Target, entry: FillEntry) -> DeclineReason | None:
    """Why ``target`` may not be set at all, or ``None`` when it may."""
    if in_shadow_root(target.element):
        return DeclineReason.IN_SHADOW_ROOT
    kind = control_kind(target.ref.tag, target.element)
    if kind is None:
        return _unlisted(target)
    if kind is not entry.kind or target.label != entry.label:
        return DeclineReason.CONTROL_CHANGED
    role = lowered(target.element, "role")
    if target.ref.tag == CUSTOM or (role is not None and role not in NATIVE_ROLES):
        return DeclineReason.CUSTOM_WIDGET
    if has_inline_handler(page, target.element):
        return DeclineReason.PAGE_SCRIPT_ATTACHED
    return None


def _is_credential(target: _Target, entry: FillEntry) -> bool:
    """Whether the target is, or was when read, a credential field.

    A password input now or at read time, an ``autocomplete`` token naming a username, a
    password, a one-time code or a passkey, or a name, id or label that says password.
    """
    element = target.element
    if entry.kind is ControlKind.PASSWORD:
        return True
    if target.ref.tag == INPUT and input_kind(element) == "password":
        return True
    tokens = set((lowered(element, "autocomplete") or "").split())
    if tokens & CREDENTIAL_AUTOCOMPLETE:
        return True
    keys = (attribute(element, "name"), attribute(element, "id"), target.label, entry.label)
    return any(key and CREDENTIAL_WORDS.search(key) for key in keys)


def _resolved(page: Page, reference: str) -> _Target | None:
    ref = decode(reference)
    element = None if ref is None else resolve(page, ref)
    if ref is None or element is None:
        return None
    kind = input_kind(element) if ref.tag == INPUT else ""
    return _Target(reference, ref, element, label_of(page, element, choice=kind in CHOICE_TYPES))


def _closed(page: Page, error: PlaywrightError) -> bool:
    return page.is_closed() or _CLOSED in str(error)


def fill_entry(page: Page, entry: FillEntry, upload_root: Path | None) -> Outcome:
    """Set one plan entry, or decline it with a reason.

    Raises:
        WindowClosedError: The window was closed; nothing more can be set.
    """
    target: _Target | None = None
    try:
        target = _resolved(page, entry.reference)
        if target is None:
            return DeclinedControl(
                reference=entry.reference, label=entry.label, reason=DeclineReason.MISSING
            )
        if _is_credential(target, entry):
            return target.declined(DeclineReason.CREDENTIAL)
        refused = _checked(page, target, entry)
        if refused is not None:
            return target.declined(refused)
        if target.ref.tag == INPUT:
            return _fill_input(target, entry.value, upload_root)
        return _fill_other(target, entry.value)
    except PlaywrightError as error:
        if _closed(page, error):
            raise WindowClosedError from error
        label = entry.label if target is None else target.label
        return DeclinedControl(
            reference=entry.reference, label=label, reason=DeclineReason.FILL_FAILED
        )
