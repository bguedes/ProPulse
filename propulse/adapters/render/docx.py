"""A :class:`CvDocument` rendered to ``.docx`` with python-docx (AD-20).

Plain built-in styles only, so an ATS parses the file reliably: the name as the title, then the
headline, the location and the contacts; then one heading per non-empty section (summary,
experience, education, certifications, languages), in that order, labelled in the CV's
language. Experience bullets are ``List Bullet`` paragraphs.

The file's metadata is the CV's own: the author is the header's name, the title
``<name> — CV``, both dates the rendering time; python-docx's template author, dates, last
editor, comments and keywords never reach the file. The result is returned as bytes; writing
it is the exporter's job.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from io import BytesIO
from typing import Final

from docx import Document
from docx.document import Document as DocxDocument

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
TITLE_SUFFIX: Final = " — CV"
CONTACT_SEPARATOR: Final = " | "
PART_SEPARATOR: Final = ", "
BULLET_STYLE: Final = "List Bullet"
SECTION_LEVEL: Final = 1
ENTRY_LEVEL: Final = 2


def _system_clock() -> datetime:
    return datetime.now(UTC)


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


def _metadata(doc: DocxDocument, cv: CvDocument, now: datetime) -> None:
    """Replace the template's metadata with the CV's own."""
    properties = doc.core_properties
    properties.author = cv.header.name
    properties.title = cv.header.name + TITLE_SUFFIX
    properties.created = now
    properties.modified = now
    properties.last_modified_by = ""
    properties.comments = ""
    properties.keywords = ""
    properties.subject = ""
    properties.category = ""


def render_docx(
    cv: CvDocument, target_language: TargetLanguage = "en", *, clock: Clock = _system_clock
) -> bytes:
    """Render ``cv`` to the bytes of a ``.docx`` file.

    Args:
        cv: The CV.
        target_language: The language it is written in, for the section labels.
        clock: The current UTC time, for the file's dates.

    Returns:
        The file's bytes.
    """
    labels = LABELS[target_language]
    doc = Document()
    _metadata(doc, cv, clock())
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
