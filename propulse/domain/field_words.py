"""The closed word lists the observed field list is decided by (story 6.4), English and French.

Every match is exact on normalised text (case-folded, accents removed, punctuation as spaces):
a whole label for the synonym table, whole words for the other lists. No list is fuzzy, and no
model reads a label (decision 6); fuzzy matching belongs to story 6.5's mapping.
"""

import re
import unicodedata
from typing import Final

from propulse.domain.ats import FieldKind, ValueSlot

_SPACES: Final = re.compile(r"\s+")
_PUNCTUATION: Final = re.compile(r"[^\w\s]|_")


def normalised(text: str) -> str:
    """``text`` case-folded, its accents removed, punctuation as spaces, spaces collapsed."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    bare = "".join(char for char in decomposed if not unicodedata.combining(char))
    return _SPACES.sub(" ", _PUNCTUATION.sub(" ", bare)).strip()


def names_any(label: str, words: tuple[str, ...]) -> bool:
    """Whether normalised ``label`` holds one of ``words`` (each a word or a phrase) whole."""
    padded = f" {normalised(label)} "
    return any(f" {normalised(word)} " in padded for word in words)


QUESTION_OPENERS: Final = (
    "why",
    "what",
    "how",
    "describe",
    "tell us",
    "explain",
    "pourquoi",
    "quel",
    "quelle",
    "quels",
    "quelles",
    "comment",
    "décrivez",
    "expliquez",
    "parlez-nous",
)
"""The closed list of words a question label starts with."""

LINK_WORDS: Final = ("linkedin", "github", "website", "portfolio")
"""A short label naming one of these is a ``link`` field (never a question, never a text area)."""
LINKEDIN_WORD: Final = ("linkedin",)
"""A link field naming LinkedIn takes the LinkedIn value."""

CV_WORDS: Final = ("cv", "resume", "curriculum")
"""A file field naming one of these takes the CV (``résumé`` normalises to ``resume``)."""
COVER_WORDS: Final = ("cover", "lettre", "letter", "motivation")
"""A file field naming one of these never takes the CV, even when it is the only file field."""

OTHER_PERSON_WORDS: Final = (
    "referrer",
    "referral",
    "referee",
    "reference",
    "référent",
    "referent",
    "manager",
    "recommandé par",
    "recommande par",
    "recommended by",
    "contact person",
    "personne à contacter",
    "personne a contacter",
    "emergency",
    "urgence",
    "parrain",
    "marraine",
    "sponsor",
    "supervisor",
    "recruiter",
    "recruteur",
)
"""An email or phone field naming another person or role: Bruno's own value never goes in it."""

FACT_WORDS: Final = (
    "salary",
    "salaire",
    "compensation",
    "rémunération",
    "notice",
    "préavis",
    "availability",
    "disponibilité",
    "start date",
    "date",
    "city",
    "ville",
    "location",
    "localisation",
    "years",
    "années",
    "number",
    "nombre",
)
"""A short factual answer: an editable custom widget naming one of these is a ``fact``."""

SYNONYMS: Final[tuple[tuple[ValueSlot, FieldKind, tuple[str, ...]], ...]] = (
    (ValueSlot.FIRST_NAME, FieldKind.IDENTITY, ("first name", "given name", "prénom")),
    (
        ValueSlot.LAST_NAME,
        FieldKind.IDENTITY,
        ("last name", "family name", "surname", "nom", "nom de famille"),
    ),
    (
        ValueSlot.FULL_NAME,
        FieldKind.IDENTITY,
        ("full name", "name", "nom complet", "nom et prénom", "prénom et nom"),
    ),
    (
        ValueSlot.EMAIL,
        FieldKind.CONTACT,
        ("email", "e-mail", "email address", "adresse e-mail", "adresse email", "courriel"),
    ),
    (
        ValueSlot.PHONE,
        FieldKind.CONTACT,
        ("phone", "phone number", "mobile", "téléphone", "numéro de téléphone"),
    ),
    (
        ValueSlot.LINKEDIN,
        FieldKind.LINK,
        ("linkedin", "linkedin profile", "linkedin url", "profil linkedin"),
    ),
)
"""The closed synonym table of the identity, contact and link slots, matched on the whole
label."""
CV_SYNONYMS: Final = ("resume", "cv", "resume/cv", "curriculum vitae")
"""The CV file's whole labels."""

SLOT_OF: Final = {
    normalised(label): (slot, kind) for slot, kind, labels in SYNONYMS for label in labels
}
OPENERS: Final = tuple(normalised(opener) for opener in QUESTION_OPENERS)
