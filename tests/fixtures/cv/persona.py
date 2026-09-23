"""The synthetic persona "Alex Example": the CV fixtures and the faithful document the tests use.

Nothing here belongs to a real person.
"""

from typing import Final

from propulse.domain.cv import (
    CredentialEntry,
    CvDocument,
    CvHeader,
    ExperienceEntry,
    LanguageEntry,
)

HEADER: Final = (
    "Alex Example",
    "Cloud Data Architect",
    "Berlin, Germany",
    "alex@example.com",
    "+49 30 0000000",
)
SUMMARY: Final = (
    "Architect with ten years in data platforms.",
    "Builds retrieval systems on managed cloud services.",
)
EXPERIENCE: Final = (
    (
        "Example Corp",
        "Lead Data Architect",
        "01/2021 - today",
        ("Python", "Kubernetes", "PostgreSQL"),
        (
            "Designed a retrieval platform serving 40 teams.",
            "Cut batch costs by 30% through workload consolidation.",
        ),
    ),
    (
        "Sample GmbH",
        "Data Engineer",
        "2016 - 2020",
        ("Python", "Spark"),
        ("Built streaming pipelines for sensor data.",),
    ),
)
EDUCATION: Final = (("MSc Computer Science", "Example University", "2014 - 2016"),)
CERTIFICATIONS: Final = (("Certified Cloud Architect", "Example Cloud", "2022"),)
LANGUAGES: Final = (("English", "C2"), ("German", "B2"))


def faithful_document() -> CvDocument:
    """The document a faithful model returns for either fixture."""
    name, headline, location, *contacts = HEADER
    return CvDocument(
        header=CvHeader(
            name=name, headline=headline, location_text=location, contacts=tuple(contacts)
        ),
        summary=SUMMARY,
        experience=tuple(
            ExperienceEntry(
                employer=employer,
                role=role,
                period_text=period,
                technologies=technologies,
                bullets=bullets,
            )
            for employer, role, period, technologies, bullets in EXPERIENCE
        ),
        education=tuple(
            CredentialEntry(title=title, issuer=issuer, period_text=period)
            for title, issuer, period in EDUCATION
        ),
        certifications=tuple(
            CredentialEntry(title=title, issuer=issuer, period_text=period)
            for title, issuer, period in CERTIFICATIONS
        ),
        languages=tuple(LanguageEntry(name=name, level=level) for name, level in LANGUAGES),
    )
