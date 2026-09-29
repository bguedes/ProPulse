"""How regular a CV's structure is, computed from the :class:`CvDocument` itself (AD-20).

A fixed list of standard checks an ATS and a recruiter expect of a CV: a name in the header, a
summary, at least one experience entry, every entry with a role, an employer and a period,
every entry with a bullet, an education or certifications section, and a languages section.
The two per-entry checks fail when there is no entry, and a blank title, name, sentence or
bullet counts as absent. The score is the share of checks passed. No model is asked: the
structure answers.

Each check has a code, for the audit log, and a label, for the page; neither holds CV text.
"""

from collections.abc import Callable, Mapping
from typing import Final

from pydantic import BaseModel, ConfigDict

from propulse.domain.cv import CvDocument

type Check = Callable[[CvDocument], bool]


def _has_name(doc: CvDocument) -> bool:
    return bool(doc.header.name.strip())


def _has_summary(doc: CvDocument) -> bool:
    return any(sentence.strip() for sentence in doc.summary)


def _has_experience(doc: CvDocument) -> bool:
    return bool(doc.experience)


def _entries_complete(doc: CvDocument) -> bool:
    return bool(doc.experience) and all(
        entry.role.strip() and entry.employer.strip() and entry.period_text.strip()
        for entry in doc.experience
    )


def _entries_have_bullets(doc: CvDocument) -> bool:
    return bool(doc.experience) and all(
        any(bullet.strip() for bullet in entry.bullets) for entry in doc.experience
    )


def _has_credentials(doc: CvDocument) -> bool:
    return any(entry.title.strip() for entry in (*doc.education, *doc.certifications))


def _has_languages(doc: CvDocument) -> bool:
    return any(language.name.strip() for language in doc.languages)


CHECKS: Final[tuple[tuple[str, Check], ...]] = (
    ("header_name", _has_name),
    ("summary", _has_summary),
    ("experience", _has_experience),
    ("entry_fields", _entries_complete),
    ("entry_bullets", _entries_have_bullets),
    ("credentials", _has_credentials),
    ("languages", _has_languages),
)
CHECK_LABELS: Final[Mapping[str, str]] = {
    "header_name": "a name in the header",
    "summary": "a summary",
    "experience": "at least one experience entry",
    "entry_fields": "every experience entry has a role, an employer and a period",
    "entry_bullets": "every experience entry has at least one bullet",
    "credentials": "an education or certifications section",
    "languages": "a languages section",
}


class SectionRegularity(BaseModel):
    """The result of the standard structure checks on one CV.

    Attributes:
        checks: How many checks ran.
        passed: How many passed.
        score: ``passed / checks``, between 0 and 1.
        failed: The codes of the checks that failed, in the order they ran (labels in
            :data:`CHECK_LABELS`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    checks: int
    passed: int
    score: float
    failed: tuple[str, ...] = ()


def section_regularity(doc: CvDocument) -> SectionRegularity:
    """Run the standard structure checks on ``doc``.

    Returns:
        How many of :data:`CHECKS` passed, the score and the failed checks' codes.
    """
    failed = tuple(code for code, check in CHECKS if not check(doc))
    passed = len(CHECKS) - len(failed)
    return SectionRegularity(
        checks=len(CHECKS), passed=passed, score=passed / len(CHECKS), failed=failed
    )
