"""A :class:`CvDocument` rendered to ``.docx`` with python-docx (AD-20).

Plain built-in styles only, so an ATS parses the file reliably: the name as the title, then the
headline, the location and the contacts; then one heading per non-empty section (summary,
experience, education, certifications, languages), in that order, labelled in the CV's
language. Experience bullets are ``List Bullet`` paragraphs.

The file's metadata is the CV's own: the author is the header's name, the title
``<name> — CV``, both dates the rendering time; python-docx's template author, dates, last
editor, comments and keywords never reach the file. Its language, in the core properties and
in the default and ``Normal`` styles, is the CV's: ``en-GB`` for ``en`` (a European reader;
the codebase had no locale mapping to follow) and ``fr-FR`` for ``fr``, so a spell checker and
a screen reader treat the text as what it is.

Every string is cleaned of the control characters XML 1.0 forbids (a PDF extraction can leave a
form feed, U+000C, in a line), which python-docx would otherwise refuse to write. The result
is returned as bytes; writing it is the exporter's job.
"""

import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from io import BytesIO
from typing import Final

from docx import Document
from docx.document import Document as DocxDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from propulse.domain.cv import CredentialEntry, CvDocument, ExperienceEntry
from propulse.domain.offers import TargetLanguage

type Clock = Callable[[], datetime]

LABELS: Final[Mapping[TargetLanguage, Mapping[str, str]]] = {
    "en": {
        "summary": "Summary",
        "experience": "Experience",
        "education": "Education",
        "certifications": "Certifications",
        "languages": "Languages",
        "technologies": "Technologies: ",
    },
    "fr": {
        "summary": "Profil",
        "experience": "Expérience",
        "education": "Formation",
        "certifications": "Certifications",
        "languages": "Langues",
        "technologies": "Technologies : ",
    },
}
LANGUAGE_TAGS: Final[Mapping[TargetLanguage, str]] = {"en": "en-GB", "fr": "fr-FR"}
NORMAL_STYLE: Final = "Normal"
TITLE_SUFFIX: Final = " — CV"
CONTACT_SEPARATOR: Final = " | "
PART_SEPARATOR: Final = ", "
BULLET_STYLE: Final = "List Bullet"
SECTION_LEVEL: Final = 1
ENTRY_LEVEL: Final = 2
_XML_INVALID: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _xml_safe(value: object) -> object:
    """``value`` with the XML-invalid control characters removed from every string in it."""
    if isinstance(value, str):
        return _XML_INVALID.sub("", value)
    if isinstance(value, dict):
        return {key: _xml_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_xml_safe(item) for item in value]
    return value


def xml_safe_document(cv: CvDocument) -> CvDocument:
    """``cv`` with every control character but tab, line feed and carriage return removed."""
    return CvDocument.model_validate(_xml_safe(cv.model_dump()))


def _joined(*parts: str, separator: str = PART_SEPARATOR) -> str:
    return separator.join(part for part in parts if part)


def _header(doc: DocxDocument, cv: CvDocument) -> None:
    header = cv.header
    doc.add_heading(header.name, level=0)
    for line in (
        header.headline,
        header.location_text,
        _joined(*header.contacts, separator=CONTACT_SEPARATOR),
    ):
        if line:
            doc.add_paragraph(line)


def _experience(doc: DocxDocument, entry: ExperienceEntry, technologies: str) -> None:
    doc.add_heading(_joined(entry.role, entry.employer), level=ENTRY_LEVEL)
    if entry.period_text:
        doc.add_paragraph(entry.period_text)
    if entry.technologies:
        doc.add_paragraph(technologies + PART_SEPARATOR.join(entry.technologies))
    for bullet in entry.bullets:
        doc.add_paragraph(bullet, style=BULLET_STYLE)


def _credentials(doc: DocxDocument, heading: str, entries: tuple[CredentialEntry, ...]) -> None:
    if not entries:
        return
    doc.add_heading(heading, level=SECTION_LEVEL)
    for entry in entries:
        doc.add_paragraph(_joined(entry.title, entry.issuer, entry.period_text))


def _set_language(doc: DocxDocument, tag: str) -> None:
    """Make ``tag`` the language of the document defaults and of the ``Normal`` style."""
    styles = doc.styles.element
    for default in styles.iter(qn("w:docDefaults")):
        for lang in default.iter(qn("w:lang")):
            lang.set(qn("w:val"), tag)
    run_properties = doc.styles[NORMAL_STYLE].element.get_or_add_rPr()
    lang = run_properties.find(qn("w:lang"))
    if lang is None:
        lang = OxmlElement("w:lang")
        run_properties.append(lang)
    lang.set(qn("w:val"), tag)


def _metadata(
    doc: DocxDocument, cv: CvDocument, target_language: TargetLanguage, now: datetime
) -> None:
    """Replace the template's metadata with the CV's own, its language included."""
    tag = LANGUAGE_TAGS[target_language]
    properties = doc.core_properties
    properties.author = cv.header.name
    properties.title = cv.header.name + TITLE_SUFFIX
    properties.language = tag
    properties.created = now
    properties.modified = now
    properties.last_modified_by = ""
    properties.comments = ""
    properties.keywords = ""
    properties.subject = ""
    properties.category = ""
    _set_language(doc, tag)


def render_docx(
    cv: CvDocument, target_language: TargetLanguage = "en", *, clock: Clock = _system_clock
) -> bytes:
    """Render ``cv`` to the bytes of a ``.docx`` file.

    Args:
        cv: The CV.
        target_language: The language it is written in, for the section labels and the
            file's language.
        clock: The current UTC time, for the file's dates.

    Returns:
        The file's bytes.
    """
    labels = LABELS[target_language]
    cv = xml_safe_document(cv)
    doc = Document()
    _metadata(doc, cv, target_language, clock())
    _header(doc, cv)
    if cv.summary:
        doc.add_heading(labels["summary"], level=SECTION_LEVEL)
        doc.add_paragraph(" ".join(cv.summary))
    if cv.experience:
        doc.add_heading(labels["experience"], level=SECTION_LEVEL)
        for entry in cv.experience:
            _experience(doc, entry, labels["technologies"])
    _credentials(doc, labels["education"], cv.education)
    _credentials(doc, labels["certifications"], cv.certifications)
    if cv.languages:
        doc.add_heading(labels["languages"], level=SECTION_LEVEL)
        for language in cv.languages:
            doc.add_paragraph(_joined(language.name, language.level, separator=" — "))
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
