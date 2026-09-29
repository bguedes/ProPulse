"""What the ``.docx`` and the ``.pdf`` renderers share, so the two files never disagree (AD-20).

The section labels in each CV language, the language tags of the file's metadata, the file's
title (``<name> — CV``, or ``CV`` for a nameless header), the separators, and the cleaning of
the control characters XML 1.0 forbids (a PDF extraction can leave a form feed, U+000C, in a
line), DEL and the C1 controls (U+007F to U+009F) with them. Both renderers read these from here and
nowhere else.
"""

import re
from collections.abc import Mapping
from typing import Final

from propulse.domain.cv import CvDocument
from propulse.domain.offers import TargetLanguage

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
TITLE_SUFFIX: Final = " — CV"
FALLBACK_TITLE: Final = "CV"
CONTACT_SEPARATOR: Final = " | "
PART_SEPARATOR: Final = ", "
LEVEL_SEPARATOR: Final = " — "
_XML_INVALID: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _xml_safe(value: object) -> object:
    """``value`` with the XML-invalid, DEL and C1 controls removed from every string in it."""
    if isinstance(value, str):
        return _XML_INVALID.sub("", value)
    if isinstance(value, dict):
        return {key: _xml_safe(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_xml_safe(item) for item in value]
    return value


def xml_safe_document(cv: CvDocument) -> CvDocument:
    """``cv`` with every C0 and C1 control but tab, line feed and carriage return removed."""
    return CvDocument.model_validate(_xml_safe(cv.model_dump()))


def document_title(name: str) -> str:
    """The file's title: ``<name> — CV``, or ``CV`` when the header has no name."""
    return name + TITLE_SUFFIX if name.strip() else FALLBACK_TITLE


def joined(*parts: str, separator: str = PART_SEPARATOR) -> str:
    """The non-empty ``parts`` joined by ``separator``."""
    return separator.join(part for part in parts if part)
