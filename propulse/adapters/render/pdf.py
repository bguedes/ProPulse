"""A :class:`CvDocument` rendered to ``.pdf`` with ReportLab (AD-20).

The same object as the ``.docx``, drawn in the same order with the same labels (both come from
:mod:`.labels`): the name, then the headline, the location and the contacts; then one heading
per non-empty section (summary, experience, education, certifications, languages). Experience
bullets are a bulleted list. The text is real, selectable text in the standard Helvetica family
(regular and bold) with WinAnsi encoding, so no font file is embedded and no system font is
needed.

WinAnsi holds the French letters, ``œ``, ``€`` and ``—``, but not every character: one it
cannot encode is replaced by its NFKD base letters when those encode (``ő`` becomes ``o``,
``ﬁ`` becomes ``fi``), else by ``?`` (``→``, ``✓``, CJK). Before that, a format character
(zero-width space or joiner, soft hyphen) is dropped, and U+2010, U+2011 and U+2212 become
``-``. The C0 and C1 controls are dropped first, as for the ``.docx``.

The file's metadata is the CV's own: the author is the header's name, the title
``<name> — CV`` (``CV`` for a nameless header), the language ``en-GB`` or ``fr-FR``.
ReportLab's invariant mode fixes the dates and the file identifier, so the same CV always gives
the same bytes. The result is
returned as bytes; writing it is the exporter's job.
"""

import unicodedata
from io import BytesIO
from typing import Final
from xml.sax.saxutils import escape

from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Flowable,
    ListFlowable,
    ListItem,
    Paragraph,
    SimpleDocTemplate,
)

from propulse.adapters.render.labels import (
    CONTACT_SEPARATOR,
    LABELS,
    LANGUAGE_TAGS,
    LEVEL_SEPARATOR,
    PART_SEPARATOR,
    document_title,
    joined,
    xml_safe_document,
)
from propulse.domain.cv import CredentialEntry, CvDocument, ExperienceEntry
from propulse.domain.offers import TargetLanguage

ENCODING: Final = "cp1252"  # WinAnsi, as ReportLab draws the standard fonts
REPLACEMENT: Final = "?"
KEPT_CONTROLS: Final = "\t\n\r"
CONTROL_CATEGORY: Final = "Cc"
FORMAT_CATEGORY: Final = "Cf"
HYPHEN: Final = "-"
HYPHENS: Final = frozenset({"\u2010", "\u2011", "\u2212"})  # hyphen, non-breaking, minus
REGULAR_FONT: Final = "Helvetica"
BOLD_FONT: Final = "Helvetica-Bold"
CREATOR: Final = "ProPulse"
MARGIN: Final = 18 * mm
BULLET: Final = "•"
BULLET_INDENT: Final = 12

_BODY: Final = ParagraphStyle(
    "Body", fontName=REGULAR_FONT, fontSize=10, leading=13, alignment=TA_LEFT, spaceAfter=2
)
_NAME: Final = ParagraphStyle(
    "Name", parent=_BODY, fontName=BOLD_FONT, fontSize=18, leading=22, spaceAfter=4
)
_SECTION: Final = ParagraphStyle(
    "Section",
    parent=_BODY,
    fontName=BOLD_FONT,
    fontSize=13,
    leading=16,
    spaceBefore=8,
    spaceAfter=4,
)
_ENTRY: Final = ParagraphStyle(
    "Entry", parent=_BODY, fontName=BOLD_FONT, fontSize=11, leading=14, spaceBefore=4
)


def _encodes(text: str) -> bool:
    try:
        text.encode(ENCODING)
    except UnicodeEncodeError:
        return False
    return all(
        char in KEPT_CONTROLS or unicodedata.category(char) != CONTROL_CATEGORY for char in text
    )


def _drawable(char: str) -> str:
    """``char`` as WinAnsi can draw it: kept, dropped, a hyphen, its base letters, or ``?``.

    A format character (category ``Cf``: zero-width, soft hyphen) is dropped; a hyphen or minus
    sign WinAnsi lacks becomes ``-``; any other it lacks becomes its NFKD base letters when
    those encode, else ``?``.
    """
    if unicodedata.category(char) == FORMAT_CATEGORY:
        return ""
    if _encodes(char):
        return char
    if char in HYPHENS:
        return HYPHEN
    base = "".join(
        part for part in unicodedata.normalize("NFKD", char) if not unicodedata.combining(part)
    )
    return base if base and _encodes(base) else REPLACEMENT


def winansi(text: str) -> str:
    """``text`` with every character WinAnsi cannot encode replaced (see the module notes)."""
    return "".join(_drawable(char) for char in text)


def _paragraph(text: str, style: ParagraphStyle = _BODY) -> Paragraph:
    """A paragraph drawing ``text`` as is: WinAnsi-safe and escaped from Paragraph markup."""
    return Paragraph(escape(winansi(text)), style)


def _header(cv: CvDocument) -> list[Flowable]:
    header = cv.header
    lines = (
        header.headline,
        header.location_text,
        joined(*header.contacts, separator=CONTACT_SEPARATOR),
    )
    return [_paragraph(header.name, _NAME), *(_paragraph(line) for line in lines if line)]


def _bullets(bullets: tuple[str, ...]) -> ListFlowable:
    items = [ListItem(_paragraph(bullet), value=BULLET) for bullet in bullets]
    return ListFlowable(
        items,
        bulletType="bullet",
        start=BULLET,
        bulletFontName=REGULAR_FONT,
        leftIndent=BULLET_INDENT,
    )


def _experience(entry: ExperienceEntry, technologies: str) -> list[Flowable]:
    flowables: list[Flowable] = [_paragraph(joined(entry.role, entry.employer), _ENTRY)]
    if entry.period_text:
        flowables.append(_paragraph(entry.period_text))
    if entry.technologies:
        flowables.append(_paragraph(technologies + PART_SEPARATOR.join(entry.technologies)))
    if entry.bullets:
        flowables.append(_bullets(entry.bullets))
    return flowables


def _credentials(heading: str, entries: tuple[CredentialEntry, ...]) -> list[Flowable]:
    if not entries:
        return []
    lines = (joined(entry.title, entry.issuer, entry.period_text) for entry in entries)
    return [_paragraph(heading, _SECTION), *(_paragraph(line) for line in lines)]


def _story(cv: CvDocument, target_language: TargetLanguage) -> list[Flowable]:
    """The flowables of ``cv``, in the order and with the labels of the ``.docx``."""
    labels = LABELS[target_language]
    story = _header(cv)
    if cv.summary:
        story += [_paragraph(labels["summary"], _SECTION), _paragraph(" ".join(cv.summary))]
    if cv.experience:
        story.append(_paragraph(labels["experience"], _SECTION))
        for entry in cv.experience:
            story += _experience(entry, labels["technologies"])
    story += _credentials(labels["education"], cv.education)
    story += _credentials(labels["certifications"], cv.certifications)
    if cv.languages:
        story.append(_paragraph(labels["languages"], _SECTION))
        story += [
            _paragraph(joined(language.name, language.level, separator=LEVEL_SEPARATOR))
            for language in cv.languages
        ]
    return story


def render_pdf(cv: CvDocument, target_language: TargetLanguage = "en") -> bytes:
    """Render ``cv`` to the bytes of a ``.pdf`` file; the same CV always gives the same bytes.

    Args:
        cv: The CV.
        target_language: The language it is written in, for the section labels and the
            file's language.

    Returns:
        The file's bytes.
    """
    cv = xml_safe_document(cv)
    buffer = BytesIO()
    template = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=MARGIN,
        bottomMargin=MARGIN,
        title=document_title(cv.header.name),
        author=cv.header.name,
        subject="",
        creator=CREATOR,
        keywords=[],
        lang=LANGUAGE_TAGS[target_language],
        invariant=1,
    )
    template.build(_story(cv, target_language))
    return buffer.getvalue()
