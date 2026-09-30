"""The CV domain: fidelity normalisation, the claim set, the profile and the summary."""

import pytest
from pydantic import ValidationError

from propulse.domain.claims import (
    DEFAULT_REQUIRED_KINDS,
    ClaimKind,
    derive_claims,
    fingerprint,
    with_requirements,
)
from propulse.domain.cv import (
    CredentialEntry,
    CvDocument,
    CvHeader,
    ExperienceEntry,
    summarize,
)
from propulse.domain.cv_fidelity import (
    checked_fields,
    dehyphenate,
    find_unsupported,
    normalise,
    source_coverage,
)
from propulse.domain.hashing import short_hash
from propulse.domain.profile import derive_profile
from tests.fixtures.cv.persona import faithful_document

SOURCE = """
Alex Example
Cloud Data Architect – Berlin, Germany
Example Corp | Lead Data Architect | 01/2021 — today
• Designed a “retrieval” platform   serving 40 teams.
Tools: Python, Kubernetes
Certified Cloud Architect (Example Cloud, 2022)
"""


def _doc(**experience: object) -> CvDocument:
    entry = {
        "employer": "Example Corp",
        "role": "Lead Data Architect",
        "period_text": "01/2021 - today",
        "technologies": ("Python", "Kubernetes"),
        "bullets": ('Designed a "retrieval" platform serving 40 teams.',),
        **experience,
    }
    return CvDocument(
        header=CvHeader(name="Alex Example", headline="Cloud Data Architect"),
        experience=(ExperienceEntry.model_validate(entry),),
        certifications=(
            CredentialEntry(title="Certified Cloud Architect", issuer="Example Cloud"),
        ),
    )


# --------------------------------------------------------------------------- normalise


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Lead\n\tData   Architect ", "lead data architect"),
        ("01/2021 – today", "01/2021 - today"),
        ("01/2021 — today", "01/2021 - today"),
        ("“quoted” ‘single’", "\"quoted\" 'single'"),
        ("• Built pipelines", "built pipelines"),
        ("▪ Built pipelines", "built pipelines"),
        ("STRASSE", "strasse"),
        ("Straße", "strasse"),
        ("ﬁle", "file"),  # NFKC folds the ligature
    ],
)
def test_normalise_folds_case_width_dashes_quotes_bullets_and_space(
    raw: str, expected: str
) -> None:
    assert normalise(raw) == expected


# --------------------------------------------------------------------------- fidelity


def test_a_verbatim_document_is_faithful_despite_typography() -> None:
    assert find_unsupported(_doc(), SOURCE) == []


def test_the_persona_document_is_faithful_to_its_own_fields() -> None:
    doc = faithful_document()
    source = "\n".join(checked_fields(doc))

    assert find_unsupported(doc, source) == []


def test_a_fabricated_bullet_is_reported() -> None:
    invented = "Led a team of 200 engineers."
    doc = _doc(bullets=("Designed a “retrieval” platform serving 40 teams.", invented))

    assert find_unsupported(doc, SOURCE) == [invented]


def test_a_rephrased_bullet_is_reported_even_if_close() -> None:
    doc = _doc(bullets=("Designed a retrieval platform that serves 40 teams.",))

    assert find_unsupported(doc, SOURCE) == ["Designed a retrieval platform that serves 40 teams."]


def test_every_field_kind_is_checked() -> None:
    doc = CvDocument(
        header=CvHeader(name="N1", headline="N2", location_text="N3", contacts=("N4",)),
        summary=("N5",),
        experience=(
            ExperienceEntry(
                employer="N6", role="N7", period_text="N8", technologies=("N9",), bullets=("N10",)
            ),
        ),
        education=(CredentialEntry(title="N11", issuer="N12", period_text="N13"),),
        certifications=(CredentialEntry(title="N14", issuer="N15", period_text="N16"),),
        languages=(),
    )

    assert find_unsupported(doc, "nothing") == [f"N{index}" for index in range(1, 17)]


def test_language_names_and_levels_are_checked_and_an_empty_level_passes() -> None:
    doc = faithful_document()
    source = "\n".join(value for value in checked_fields(doc))
    english, german = doc.languages
    invented = doc.model_copy(
        update={"languages": (english.model_copy(update={"level": "native"}), german)}
    )
    no_level = doc.model_copy(
        update={"languages": (english.model_copy(update={"level": ""}), german)}
    )

    assert "C2" in source.split("\n")
    assert find_unsupported(doc, source) == []
    assert find_unsupported(invented, source) == ["native"]
    assert find_unsupported(no_level, source.replace("C2", "")) == []


def test_empty_fields_and_duplicates_are_not_reported_twice() -> None:
    doc = _doc(role="", technologies=("Rust", "Rust"))

    assert find_unsupported(doc, SOURCE) == ["Rust"]


def test_the_document_is_frozen() -> None:
    doc = _doc()

    with pytest.raises(ValidationError):
        doc.header.name = "Someone Else"  # type: ignore[misc]


# --------------------------------------------------------------------------- claims


def test_claims_are_one_per_bullet_technology_and_certification_then_the_new_kinds() -> None:
    claims = derive_claims(faithful_document()).claims

    kinds = [claim.kind for claim in claims]
    texts = [claim.text for claim in claims]
    assert texts[:8] == [
        "Designed a retrieval platform serving 40 teams.",
        "Cut batch costs by 30% through workload consolidation.",
        "Python",
        "Kubernetes",
        "PostgreSQL",
        "Built streaming pipelines for sensor data.",
        "Spark",  # Python repeats in the second position: one claim only
        "Certified Cloud Architect",
    ]
    assert kinds.count(ClaimKind.BULLET) == 3
    assert kinds.count(ClaimKind.TECHNOLOGY) == 4
    assert kinds.count(ClaimKind.CERTIFICATION) == 1
    assert (kinds.count(ClaimKind.SUMMARY), kinds.count(ClaimKind.POSITION)) == (2, 2)
    assert (kinds.count(ClaimKind.EDUCATION), kinds.count(ClaimKind.LANGUAGE)) == (1, 2)


def test_a_fingerprint_is_the_short_hash_of_the_normalised_text() -> None:
    claims = derive_claims(faithful_document())

    assert claims.claims[0].fingerprint == short_hash(normalise(claims.claims[0].text))
    assert fingerprint("  PYTHON ") == fingerprint("python")
    assert len(claims.fingerprints()) == len(claims.claims)


def test_claims_are_deterministic() -> None:
    assert derive_claims(faithful_document()) == derive_claims(faithful_document())


def test_empty_texts_yield_no_claim() -> None:
    doc = _doc(technologies=("", " "), bullets=())

    assert [claim.text for claim in derive_claims(doc).claims] == [
        "Certified Cloud Architect",
        "Lead Data Architect — Example Corp (01/2021 - today)",
    ]


def test_required_flags_are_resolved_by_fingerprint() -> None:
    claims = derive_claims(faithful_document())
    first = claims.claims[0].fingerprint

    statuses = with_requirements(claims, {first: True, "unknown": True})

    defaults = [status.kind in DEFAULT_REQUIRED_KINDS for status in statuses[1:]]
    assert [status.required for status in statuses] == [True, *defaults]
    assert any(defaults) and not all(defaults)


# --------------------------------------------------------------------------- profile and summary


def test_the_profile_is_derived_deterministically() -> None:
    profile = derive_profile(faithful_document())

    assert profile.skills == ("Python", "Kubernetes", "PostgreSQL", "Spark")
    assert profile.location_text == "Berlin, Germany"
    assert [language.name for language in profile.languages] == ["English", "German"]
    assert profile.latest_role is not None
    assert profile.latest_role.role == "Lead Data Architect"


def test_a_cv_without_experience_has_no_latest_role() -> None:
    profile = derive_profile(CvDocument(header=CvHeader(name="Alex Example")))

    assert profile.latest_role is None
    assert profile.skills == ()


def test_the_summary_counts_sections_and_lists_experience() -> None:
    summary = summarize(faithful_document(), claim_count=8, voice_samples=1)

    assert summary.summary_sentences == 2
    assert [(line.employer, line.role, line.period_text) for line in summary.experience] == [
        ("Example Corp", "Lead Data Architect", "01/2021 - today"),
        ("Sample GmbH", "Data Engineer", "2016 - 2020"),
    ]
    assert (summary.education, summary.certifications, summary.languages) == (1, 1, 2)
    assert (summary.voice_samples, summary.claim_count) == (1, 8)


# --------------------------------------------------------------------------- hyphenation, coverage


def test_a_line_break_hyphenation_in_the_source_still_matches() -> None:
    doc = _doc(bullets=("Designed a retrieval architecture serving 40 teams.",))
    source = SOURCE + "Designed a retrieval archi-\ntecture serving 40 teams.\n"

    assert find_unsupported(doc, source) == []
    assert dehyphenate("archi-\n  tecture") == "architecture"


def test_a_genuine_hyphen_still_matches_on_one_line_or_at_a_line_end() -> None:
    doc = _doc(bullets=("Built long-term partnerships.",))

    assert find_unsupported(doc, SOURCE + "Built long-term partnerships.\n") == []
    assert find_unsupported(doc, SOURCE + "Built long-\nterm partnerships.\n") == []


def test_the_document_side_is_never_dehyphenated() -> None:
    doc = _doc(bullets=("Built longterm partnerships.",))

    assert find_unsupported(doc, SOURCE + "Built long-term partnerships.\n") == [
        "Built longterm partnerships."
    ]


def test_coverage_counts_non_trivial_lines_the_document_accounts_for() -> None:
    doc = faithful_document()
    source = "\n".join(
        [
            "Summary",  # one word: trivial
            "Alex Example",
            "Designed a retrieval platform serving 40 teams.",
            "Volunteered at the local library every weekend.",  # omitted by the model
        ]
    )

    coverage = source_coverage(doc, source)

    assert (coverage.total_lines, coverage.unmatched_lines, coverage.percent) == (3, 1, 66)


def test_an_empty_source_is_fully_covered() -> None:
    assert source_coverage(faithful_document(), "").percent == 100
