"""The canonical profile, derived deterministically from the CV.

Skills (the ordered union of every experience's technologies), the location text, the
languages and the latest role. Sector preferences and scoring criteria arrive with scoring,
in story 2.4.
"""

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvDocument, LanguageEntry
from propulse.domain.cv_fidelity import normalise


class LatestRole(BaseModel):
    """The first experience entry: the CV lists the most recent position first."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    employer: str
    role: str
    period_text: str


class Profile(BaseModel):
    """The profile scoring reads.

    Attributes:
        skills: Every technology, in first-seen order, without normalised duplicates.
        location_text: The header's location, as written.
        languages: The languages, as in the CV.
        latest_role: The first experience entry, or ``None`` when there is none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    skills: tuple[str, ...] = ()
    location_text: str = ""
    languages: tuple[LanguageEntry, ...] = ()
    latest_role: LatestRole | None = None


def derive_profile(doc: CvDocument) -> Profile:
    """Derive the profile of ``doc``.

    Args:
        doc: The CV.

    Returns:
        The profile.
    """
    seen: set[str] = set()
    skills: list[str] = []
    for item in doc.experience:
        for tech in item.technologies:
            key = normalise(tech)
            if key and key not in seen:
                seen.add(key)
                skills.append(tech)
    latest = None
    if doc.experience:
        first = doc.experience[0]
        latest = LatestRole(employer=first.employer, role=first.role, period_text=first.period_text)
    return Profile(
        skills=tuple(skills),
        location_text=doc.header.location_text,
        languages=doc.languages,
        latest_role=latest,
    )
