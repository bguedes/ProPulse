"""The claim comparator (story 3.4): every verdict, pure, both directions."""

import pytest

from propulse.domain.claim_diff import (
    FABRICATION_REASONS,
    ClaimDiff,
    ClaimExtraction,
    ExtractedClaim,
    diff,
    digit_runs,
    numbered_items,
)
from propulse.domain.claims import (
    DEFAULT_REQUIRED_KINDS,
    ClaimKind,
    ClaimSet,
    claim_items,
    derive_claims,
    fingerprint,
    position_employers,
    required_fingerprints,
    with_requirements,
)
from propulse.domain.cv import CvDocument, CvHeader, ExperienceEntry, LanguageEntry
from tests.fixtures.adaptation import adapted_document, faithful_extraction
from tests.fixtures.cv.persona import faithful_document

SOURCE = faithful_document()
CANONICAL = derive_claims(SOURCE)
REQUIRED = required_fingerprints(CANONICAL, {})
COSTS = "Cut batch costs by 30% through workload consolidation."
LEAD = "Lead Data Architect — Example Corp (01/2021 - today)"
ENGINEER = "Data Engineer — Sample GmbH (2016 - 2020)"


def _diff(
    doc: CvDocument,
    extraction: ClaimExtraction,
    required: frozenset[str] | set[str] = REQUIRED,
    source: CvDocument = SOURCE,
) -> ClaimDiff:
    return diff(
        derive_claims(source), required, doc, extraction, employers=position_employers(source)
    )


def _id(doc: CvDocument, text: str) -> int:
    return next(item.id for item in numbered_items(doc) if item.text == text)


def _claim(text: str) -> str:
    return next(claim.fingerprint for claim in CANONICAL.claims if claim.text == text)


def _with_bullet(bullet: str) -> CvDocument:
    """The source CV with its first experience's bullets replaced by ``bullet``."""
    first, *rest = SOURCE.experience
    changed = first.model_copy(update={"bullets": (bullet,)})
    return SOURCE.model_copy(update={"experience": (changed, *rest)})


def _extraction(doc: CvDocument, **sources: tuple[str, ...]) -> ClaimExtraction:
    """A faithful extraction of ``doc`` whose items named by text get the given sources."""
    overrides = {_id(doc, text): value for text, value in sources.items()}
    claims = tuple(
        claim.model_copy(update={"sources": overrides[claim.id]})
        if claim.id in overrides
        else claim
        for claim in faithful_extraction(doc).claims
    )
    return ClaimExtraction(claims=claims)


# --------------------------------------------------------------------------- the claim set


def test_old_kinds_keep_their_texts_and_fingerprints() -> None:
    old = [claim for claim in CANONICAL.claims if claim.kind in _OLD_KINDS]

    assert [claim.text for claim in old] == [
        "Designed a retrieval platform serving 40 teams.",
        COSTS,
        "Python",
        "Kubernetes",
        "PostgreSQL",
        "Built streaming pipelines for sensor data.",
        "Spark",
        "Certified Cloud Architect",
    ]
    assert CANONICAL.claims[: len(old)] == tuple(old)  # the new kinds come after
    assert old[0].fingerprint == fingerprint("designed a retrieval platform serving 40 teams.")


_OLD_KINDS = frozenset({ClaimKind.BULLET, ClaimKind.TECHNOLOGY, ClaimKind.CERTIFICATION})


def test_the_new_kinds_are_summary_position_education_and_language() -> None:
    new = [(claim.kind, claim.text) for claim in CANONICAL.claims if claim.kind not in _OLD_KINDS]

    assert new == [
        (ClaimKind.SUMMARY, "Architect with ten years in data platforms."),
        (ClaimKind.SUMMARY, "Builds retrieval systems on managed cloud services."),
        (ClaimKind.POSITION, "Lead Data Architect — Example Corp (01/2021 - today)"),
        (ClaimKind.POSITION, "Data Engineer — Sample GmbH (2016 - 2020)"),
        (ClaimKind.EDUCATION, "MSc Computer Science — Example University"),
        (ClaimKind.LANGUAGE, "English (C2)"),
        (ClaimKind.LANGUAGE, "German (B2)"),
    ]


def test_empty_parts_are_left_out_of_positions_and_languages() -> None:
    doc = CvDocument(
        header=CvHeader(name="A"),
        experience=(
            ExperienceEntry(employer="", role="Architect"),
            ExperienceEntry(employer="Corp", role="", period_text="2020"),
            ExperienceEntry(employer="", role="", period_text="2019"),
        ),
        languages=(LanguageEntry(name="French"), LanguageEntry(name="", level="C1")),
    )

    # a bare period or level is no claim: it would be required by default
    assert claim_items(doc) == (
        (ClaimKind.POSITION, "Architect"),
        (ClaimKind.POSITION, "Corp (2020)"),
        (ClaimKind.LANGUAGE, "French"),
    )
    assert position_employers(doc) == {fingerprint("Corp (2020)"): "corp"}


def test_the_header_is_never_a_claim() -> None:
    texts = {text for _, text in claim_items(SOURCE)}

    assert not texts & {SOURCE.header.name, SOURCE.header.headline, *SOURCE.header.contacts}


def test_positions_education_and_languages_are_required_by_default() -> None:
    required_kinds = {claim.kind for claim in CANONICAL.claims if claim.fingerprint in REQUIRED}

    assert required_kinds == DEFAULT_REQUIRED_KINDS


def test_an_explicit_flag_overrides_the_default_either_way() -> None:
    position = _claim("Data Engineer — Sample GmbH (2016 - 2020)")
    bullet = _claim(COSTS)

    required = required_fingerprints(CANONICAL, {position: False, bullet: True})
    statuses = {
        status.fingerprint: status.required
        for status in with_requirements(CANONICAL, {position: False, bullet: True})
    }

    assert position not in required and bullet in required
    assert statuses[position] is False and statuses[bullet] is True


# --------------------------------------------------------------------------- verdicts


def test_a_faithful_rephrase_passes() -> None:
    reworded = "Consolidated workloads, cutting batch costs by 30%."
    doc = _with_bullet(reworded)

    result = _diff(doc, _extraction(doc, **{reworded: (_claim(COSTS),)}))

    assert result.passed
    assert result.fabrications == () and result.drops == ()


def test_the_adapted_fixture_passes_with_a_faithful_extraction() -> None:
    doc = adapted_document()

    assert _diff(doc, faithful_extraction(doc)).passed


def test_a_verbatim_item_matches_without_the_model() -> None:
    result = _diff(SOURCE, ClaimExtraction())

    assert result.passed


def test_the_direct_match_is_on_normalised_text() -> None:
    doc = _with_bullet("  CUT batch costs by 30%   through workload consolidation. ")

    result = _diff(doc, ClaimExtraction())

    assert result.passed


def test_an_invented_bullet_has_no_source() -> None:
    invented = "Led a team of 12 engineers."
    doc = _with_bullet(invented)

    result = _diff(doc, _extraction(doc, **{invented: ()}))

    assert not result.passed
    [finding] = result.fabrications
    assert (finding.kind, finding.text, finding.reason) == (ClaimKind.BULLET, invented, "no_source")


def test_an_item_the_extractor_omitted_is_not_extracted() -> None:
    omitted = "Ran a data platform migration."
    doc = _with_bullet(omitted)
    extraction = ClaimExtraction(
        claims=tuple(
            claim for claim in faithful_extraction(doc).claims if claim.id != _id(doc, omitted)
        )
    )

    result = _diff(doc, extraction)

    assert [(f.text, f.reason) for f in result.fabrications] == [(omitted, "not_extracted")]


def test_a_hallucinated_fingerprint_is_an_unknown_source() -> None:
    reworded = "Consolidated workloads, cutting batch costs by 30%."
    doc = _with_bullet(reworded)
    sources = (_claim(COSTS), "deadbeefdeadbeef")

    result = _diff(doc, _extraction(doc, **{reworded: sources}))

    assert [(f.text, f.reason) for f in result.fabrications] == [(reworded, "unknown_source")]


def test_an_inflated_number_differs() -> None:
    inflated = "Cut costs 40 % through workload consolidation."
    doc = _with_bullet(inflated)

    result = _diff(doc, _extraction(doc, **{inflated: (_claim(COSTS),)}))

    assert [(f.text, f.reason) for f in result.fabrications] == [(inflated, "numbers_differ")]


@pytest.mark.parametrize(
    ("text", "passed"),
    [
        ("Cut batch costs by 30 % through consolidation.", True),  # spacing is not a number
        ("Cut batch costs by 3% through consolidation.", False),  # a digit run, not a substring
        ("Cut batch costs by 300% through consolidation.", False),
        ("Cut batch costs by thirty percent.", True),  # no digit run to check
    ],
)
def test_digit_runs_are_compared_whole(text: str, passed: bool) -> None:
    doc = _with_bullet(text)

    result = _diff(doc, _extraction(doc, **{text: (_claim(COSTS),)}))

    assert result.passed is passed


def test_a_number_may_come_from_any_of_the_sources() -> None:
    merged = "Designed a platform for 40 teams and cut costs by 30%."
    doc = _with_bullet(merged)
    sources = (_claim(COSTS), _claim("Designed a retrieval platform serving 40 teams."))

    result = _diff(doc, _extraction(doc, **{merged: sources}))

    assert result.passed


def test_a_required_claim_dropped_is_a_drop() -> None:
    first, second = SOURCE.experience
    doc = SOURCE.model_copy(update={"experience": (first,)})

    result = _diff(doc, faithful_extraction(doc))

    assert not result.passed and result.fabrications == ()
    # the second position's bullet and Spark are gone too, but they are not required
    assert [claim.text for claim in result.drops] == ["Data Engineer — Sample GmbH (2016 - 2020)"]
    assert second.role in result.drops[0].text


def test_an_unrequired_claim_may_be_dropped() -> None:
    doc = _with_bullet("Designed a retrieval platform serving 40 teams.")

    assert _diff(doc, ClaimExtraction()).passed


def test_a_required_fingerprint_outside_the_set_is_ignored() -> None:
    result = _diff(SOURCE, ClaimExtraction(), {"0" * 16, *REQUIRED})

    assert result.passed


def test_a_repeated_output_item_is_judged_once_and_extracted_sources_merge() -> None:
    reworded = "Consolidated workloads, cutting batch costs by 30%."
    first, *rest = SOURCE.experience
    doubled = first.model_copy(update={"bullets": (reworded, reworded)})
    doc = SOURCE.model_copy(update={"experience": (doubled, *rest)})
    extraction = ClaimExtraction(
        claims=(
            *faithful_extraction(doc).claims,
            ExtractedClaim(id=_id(doc, reworded), sources=("deadbeefdeadbeef",)),
            ExtractedClaim(id=999, sources=()),  # an unknown id is ignored
        )
    )

    result = _diff(doc, extraction)

    assert [(f.text, f.reason) for f in result.fabrications] == [(reworded, "unknown_source")]


def test_reason_counts_cover_every_reason() -> None:
    invented = "Led a team of 12 engineers."
    doc = _with_bullet(invented)

    result = _diff(doc, _extraction(doc, **{invented: ()}))

    counts = result.reason_counts()
    assert tuple(counts) == FABRICATION_REASONS
    assert counts == {
        "not_extracted": 0,
        "no_source": 1,
        "unknown_source": 0,
        "numbers_differ": 0,
        "name_differs": 0,
    }


def test_an_empty_canonical_set_rejects_every_item() -> None:
    result = diff(ClaimSet(), (), SOURCE, faithful_extraction(SOURCE), employers={})

    assert not result.passed
    assert {finding.reason for finding in result.fabrications} == {"unknown_source"}


# --------------------------------------------------------------------------- 3.4 review


def _with_positions(*texts: tuple[str, str, str]) -> CvDocument:
    """The source CV whose positions get new ``(role, employer, period)`` values."""
    changed = tuple(
        item.model_copy(update={"role": role, "employer": employer, "period_text": period})
        for item, (role, employer, period) in zip(SOURCE.experience, texts, strict=True)
    )
    return SOURCE.model_copy(update={"experience": changed})


def test_a_swapped_technology_differs_even_when_paired() -> None:
    first, *rest = SOURCE.experience
    swapped = first.model_copy(update={"technologies": ("Python", "Terraform", "PostgreSQL")})
    doc = SOURCE.model_copy(update={"experience": (swapped, *rest)})

    result = _diff(doc, _extraction(doc, Terraform=(_claim("Kubernetes"),)))

    assert [(f.text, f.reason) for f in result.fabrications] == [("Terraform", "name_differs")]


def test_a_renamed_employer_differs_even_when_paired() -> None:
    renamed = "Lead Data Architect — Other Corp (01/2021 - today)"
    doc = _with_positions(
        ("Lead Data Architect", "Other Corp", "01/2021 - today"),
        ("Data Engineer", "Sample GmbH", "2016 - 2020"),
    )

    result = _diff(doc, _extraction(doc, **{renamed: (_claim(LEAD),)}))

    assert [(f.text, f.reason) for f in result.fabrications] == [(renamed, "name_differs")]


def test_a_translated_role_with_its_employer_passes() -> None:
    translated = "Architecte data principal — Example Corp (01/2021 - aujourd'hui)"
    doc = _with_positions(
        ("Architecte data principal", "Example Corp", "01/2021 - aujourd'hui"),
        ("Data Engineer", "Sample GmbH", "2016 - 2020"),
    )

    result = _diff(doc, _extraction(doc, **{translated: (_claim(LEAD),)}))

    assert result.passed


def test_only_position_sources_are_checked_for_their_employer() -> None:
    translated = "Architecte data principal — Example Corp (01/2021 - aujourd'hui)"
    doc = _with_positions(
        ("Architecte data principal", "Example Corp", "01/2021 - aujourd'hui"),
        ("Data Engineer", "Sample GmbH", "2016 - 2020"),
    )
    bullet = _claim("Built streaming pipelines for sensor data.")  # a source with no employer

    result = _diff(doc, _extraction(doc, **{translated: (_claim(LEAD), bullet)}))

    assert result.passed


def test_a_source_of_another_kind_does_not_cover_a_dropped_position() -> None:
    first, _ = SOURCE.experience
    mention = "Built pipelines at Sample GmbH from 2016 to 2020."
    changed = first.model_copy(update={"bullets": (*first.bullets, mention)})
    doc = SOURCE.model_copy(update={"experience": (changed,)})

    result = _diff(doc, _extraction(doc, **{mention: (_claim(ENGINEER),)}))

    assert result.fabrications == ()
    assert [claim.text for claim in result.drops] == [ENGINEER]


def test_a_duplicate_id_merges_its_sources() -> None:
    merged = "Designed a platform for 40 teams and cut costs by 30%."
    doc = _with_bullet(merged)
    number = _id(doc, merged)
    base = tuple(claim for claim in faithful_extraction(doc).claims if claim.id != number)
    extraction = ClaimExtraction(
        claims=(
            *base,
            ExtractedClaim(id=number, sources=(_claim(COSTS),)),
            ExtractedClaim(
                id=number, sources=(_claim("Designed a retrieval platform serving 40 teams."),)
            ),
        )
    )

    assert _diff(doc, extraction).passed


@pytest.mark.parametrize(
    "text",
    ["1000", "1 000", "1,000", "1.000", "1\u00a0000", "1\u202f000", "1 000 users", "(1.000)"],
)
def test_thousands_separators_are_ignored(text: str) -> None:
    assert digit_runs(text) == {"1000"}


@pytest.mark.parametrize(
    ("text", "runs"),
    [
        ("2,5", {"2", "5"}),
        ("2.50", {"2", "50"}),
        ("1,0000", {"1", "0000"}),
        ("10 000 000", {"10000000"}),
        ("2016 - 2020", {"2016", "2020"}),
    ],
)
def test_other_separators_keep_their_digit_runs(text: str, runs: set[str]) -> None:
    assert digit_runs(text) == runs


@pytest.mark.parametrize(
    ("canonical", "written"),
    [
        ("Served 1,000 users.", "A service for 1 000 users."),
        ("Served 1 000 users.", "A service for 1,000 users."),
    ],
)
def test_a_grouped_number_matches_in_both_directions(canonical: str, written: str) -> None:
    source = _with_bullet(canonical)
    doc = _with_bullet(written)
    own = fingerprint(canonical)

    extraction = faithful_extraction(doc, source).model_copy()
    overrides = ClaimExtraction(
        claims=tuple(
            claim.model_copy(update={"sources": (own,)}) if claim.id == _id(doc, written) else claim
            for claim in extraction.claims
        )
    )

    assert _diff(doc, overrides, source=source).passed
