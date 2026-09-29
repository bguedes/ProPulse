"""Section regularity: the standard structure checks, computed from the CV itself."""

import pytest

from propulse.domain.cv import (
    CredentialEntry,
    CvDocument,
    CvHeader,
    ExperienceEntry,
    LanguageEntry,
)
from propulse.domain.cv_structure import (
    CHECK_LABELS,
    CHECKS,
    SectionRegularity,
    section_regularity,
)
from tests.fixtures.cv.persona import faithful_document

ENTRY = ExperienceEntry(
    employer="Example Corp", role="Architect", period_text="2020 - 2024", bullets=("Led it.",)
)


def test_every_check_has_a_label() -> None:
    assert [code for code, _ in CHECKS] == list(CHECK_LABELS)


def test_a_complete_cv_passes_every_check() -> None:
    regularity = section_regularity(faithful_document())

    assert regularity == SectionRegularity(checks=len(CHECKS), passed=7, score=1.0)
    assert regularity.checks == 7


def test_a_sparse_cv_names_both_failed_checks() -> None:
    cv = faithful_document().model_copy(
        update={
            "summary": (),
            "experience": (ENTRY, ENTRY.model_copy(update={"bullets": ()})),
        }
    )

    regularity = section_regularity(cv)

    assert regularity.passed == 5
    assert regularity.score == pytest.approx(5 / 7)
    assert regularity.failed == ("summary", "entry_bullets")


def test_an_empty_cv_fails_every_check() -> None:
    regularity = section_regularity(CvDocument(header=CvHeader(name="  ")))

    assert regularity.failed == tuple(code for code, _ in CHECKS)
    assert regularity.passed == 0
    assert regularity.score == 0


def test_the_per_entry_checks_fail_without_an_entry() -> None:
    cv = faithful_document().model_copy(update={"experience": ()})

    assert section_regularity(cv).failed == ("experience", "entry_fields", "entry_bullets")


@pytest.mark.parametrize(
    "entry",
    [
        ENTRY.model_copy(update={"role": " "}),
        ENTRY.model_copy(update={"employer": ""}),
        ENTRY.model_copy(update={"period_text": ""}),
    ],
)
def test_an_entry_missing_a_role_employer_or_period_fails_that_check(
    entry: ExperienceEntry,
) -> None:
    cv = faithful_document().model_copy(update={"experience": (entry,)})

    assert section_regularity(cv).failed == ("entry_fields",)


def test_certifications_alone_satisfy_the_credentials_check() -> None:
    cv = CvDocument(
        header=CvHeader(name="Alex Example"),
        summary=("Architect.",),
        experience=(ENTRY,),
        certifications=(CredentialEntry(title="Certified"),),
        languages=(LanguageEntry(name="English"),),
    )

    assert section_regularity(cv).failed == ()


def test_blank_credential_titles_and_language_names_do_not_count() -> None:
    cv = faithful_document().model_copy(
        update={
            "education": (CredentialEntry(title=" ", issuer="Example University"),),
            "certifications": (CredentialEntry(title=""),),
            "languages": (LanguageEntry(name=" ", level="C2"),),
        }
    )

    assert section_regularity(cv).failed == ("credentials", "languages")


def test_a_blank_summary_or_bullet_does_not_count() -> None:
    cv = faithful_document().model_copy(
        update={"summary": ("  ",), "experience": (ENTRY.model_copy(update={"bullets": (" ",)}),)}
    )

    assert section_regularity(cv).failed == ("summary", "entry_bullets")
