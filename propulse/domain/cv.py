"""The master CV as a structured document: ordered, typed sections (AD-19 owning model).

:class:`CvDocument` is what the CV import asks the local model for, and what every later
generator and the claim-fidelity gate (AD-11) read. Each text field is copied verbatim from
the source file; :mod:`propulse.domain.cv_fidelity` rejects anything that was not. Sections
keep the source's order.

:class:`CvSummary` is what Bruno sees before confirming an import: counts, and each
experience's employer, role and period.
"""

from pydantic import BaseModel, ConfigDict


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CvHeader(_Frozen):
    """The top of the CV.

    Attributes:
        name: The person's name.
        headline: The one-line title under the name.
        location_text: Where the person is based, as written.
        contacts: Email addresses, phone numbers and profile links, as written.
    """

    name: str
    headline: str = ""
    location_text: str = ""
    contacts: tuple[str, ...] = ()


class ExperienceEntry(_Frozen):
    """One position.

    Attributes:
        employer: The employer, as written.
        role: The job title, as written.
        period_text: The dates, verbatim (for example ``03/2021 - today``).
        technologies: The technologies named for this position, in order.
        bullets: The discrete achievement lines, in order.
    """

    employer: str
    role: str
    period_text: str = ""
    technologies: tuple[str, ...] = ()
    bullets: tuple[str, ...] = ()


class CredentialEntry(_Frozen):
    """One degree or certification.

    Attributes:
        title: The degree or certificate name.
        issuer: The school or issuing body.
        period_text: The dates, verbatim.
    """

    title: str
    issuer: str = ""
    period_text: str = ""


class LanguageEntry(_Frozen):
    """One spoken language.

    Attributes:
        name: The language, as written.
        level: The level, as written (for example ``C1`` or ``native``).
    """

    name: str
    level: str = ""


class CvDocument(_Frozen):
    """The CV, section by section, in the source's order.

    Attributes:
        header: Name, headline, location and contacts.
        summary: The profile summary, one sentence per item.
        experience: The positions, most recent first as in the source.
        education: The degrees.
        certifications: The certifications.
        languages: The spoken languages.
    """

    header: CvHeader
    summary: tuple[str, ...] = ()
    experience: tuple[ExperienceEntry, ...] = ()
    education: tuple[CredentialEntry, ...] = ()
    certifications: tuple[CredentialEntry, ...] = ()
    languages: tuple[LanguageEntry, ...] = ()


class ExperienceLine(_Frozen):
    """One experience, as the import summary shows it."""

    employer: str
    role: str
    period_text: str


class CvSummary(_Frozen):
    """What an import found, shown to Bruno before he confirms.

    Attributes:
        summary_sentences: How many summary sentences.
        experience: Each experience's employer, role and period, in order.
        education: How many degrees.
        certifications: How many certifications.
        languages: How many languages.
        voice_samples: How many voice samples the version will hold.
        claim_count: How many claims the CV yields.
        source_coverage_percent: The share of non-trivial source lines the document accounts
            for; a low value means the model left something out.
        unmatched_source_lines: How many non-trivial source lines it does not account for.
    """

    summary_sentences: int
    experience: tuple[ExperienceLine, ...]
    education: int
    certifications: int
    languages: int
    voice_samples: int
    claim_count: int
    source_coverage_percent: int = 100
    unmatched_source_lines: int = 0


def summarize(
    doc: CvDocument,
    *,
    claim_count: int,
    voice_samples: int,
    coverage_percent: int = 100,
    unmatched_lines: int = 0,
) -> CvSummary:
    """Summarise ``doc`` for the confirmation step.

    Args:
        doc: The imported document.
        claim_count: How many claims it yields.
        voice_samples: How many voice samples came with it.
        coverage_percent: The source-line coverage.
        unmatched_lines: How many source lines the document does not account for.

    Returns:
        The section counts, each experience's employer, role and period, and the claim count.
    """
    return CvSummary(
        summary_sentences=len(doc.summary),
        experience=tuple(
            ExperienceLine(employer=item.employer, role=item.role, period_text=item.period_text)
            for item in doc.experience
        ),
        education=len(doc.education),
        certifications=len(doc.certifications),
        languages=len(doc.languages),
        voice_samples=voice_samples,
        claim_count=claim_count,
        source_coverage_percent=coverage_percent,
        unmatched_source_lines=unmatched_lines,
    )
