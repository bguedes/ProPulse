"""Opaque control references: how ``read_form`` names a control so ``fill_form`` finds it again.

A reference is ``<tag>|<how>|<value>[|<value>]``, each value percent-encoded: the tag is
``input``, ``textarea``, ``select`` or ``custom``; ``how`` is ``id`` (a unique id), ``name`` (a
unique name, or a radio or checkbox name and value) or ``nth`` (the position among the tag's
controls). The container treats it as opaque. Decoding is strict: anything else is no
reference at all, and the entry is declined as missing.
"""

from dataclasses import dataclass
from typing import Final
from urllib.parse import quote, unquote

INPUT: Final = "input"
TEXTAREA: Final = "textarea"
SELECT: Final = "select"
CUSTOM: Final = "custom"
TAGS: Final = frozenset({INPUT, TEXTAREA, SELECT, CUSTOM})
BY_ID: Final = "id"
BY_NAME: Final = "name"
BY_POSITION: Final = "nth"
_SEPARATOR: Final = "|"
_MAX_POSITION: Final = 10_000

CUSTOM_SELECTOR: Final = (
    "[role=combobox]:not(input):not(select), [role=listbox]:not(select), "
    "[role=textbox]:not(input):not(textarea), [role=radio]:not(input), "
    "[role=checkbox]:not(input), [role=switch]:not(input), [contenteditable]"
)
"""Custom widgets: read and reported, never driven."""

CATEGORY_SELECTORS: Final = {
    INPUT: INPUT,
    TEXTAREA: TEXTAREA,
    SELECT: SELECT,
    CUSTOM: CUSTOM_SELECTOR,
}


@dataclass(frozen=True)
class ControlRef:
    """A decoded reference."""

    tag: str
    how: str
    values: tuple[str, ...]


def encode(tag: str, how: str, *values: str) -> str:
    """The reference string for ``tag``, located ``how``, by ``values``."""
    return _SEPARATOR.join([tag, how, *(quote(value, safe="") for value in values)])


def decode(reference: str) -> ControlRef | None:
    """The reference ``reference`` names, or ``None`` when it is not one the driver writes."""
    parts = reference.split(_SEPARATOR)
    if len(parts) < 3 or parts[0] not in TAGS:
        return None
    tag, how, raw = parts[0], parts[1], parts[2:]
    values = tuple(unquote(value) for value in raw)
    if any(not value or not value.isprintable() for value in values):
        return None
    if how == BY_POSITION:
        digits = values[0] if len(values) == 1 else ""
        valid = digits.isascii() and digits.isdigit() and int(digits) < _MAX_POSITION
    elif how == BY_ID:
        valid = len(values) == 1 and tag != CUSTOM
    elif how == BY_NAME:
        valid = len(values) in (1, 2) and tag != CUSTOM
    else:
        valid = False
    return ControlRef(tag, how, values) if valid else None


def _css_character(character: str) -> str:
    if character in {"\\", '"'}:
        return "\\" + character
    if not character.isprintable():
        return f"\\{ord(character):x} "  # a CSS hex escape, closed by its space
    return character


def css_string(value: str) -> str:
    """``value`` as a double-quoted CSS string, its quotes, backslashes and controls escaped."""
    return '"' + "".join(_css_character(character) for character in value) + '"'


def attribute_selector(tag: str, how: str, values: tuple[str, ...]) -> str:
    """The CSS selector of an ``id`` or ``name`` reference on ``tag``."""
    if how == BY_ID:
        return f"{tag}[id={css_string(values[0])}]"
    selector = f"{tag}[name={css_string(values[0])}]"
    return selector if len(values) == 1 else f"{selector}[value={css_string(values[1])}]"
