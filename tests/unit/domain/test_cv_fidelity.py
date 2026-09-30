"""The CV fidelity check: word boundaries, invisible characters and per-entry scope."""

import pytest

from propulse.domain.cv import CvDocument, CvHeader, ExperienceEntry
from propulse.domain.cv_fidelity import find_unsupported, normalise


def _entries(*entries: ExperienceEntry) -> CvDocument:
    return CvDocument(header=CvHeader(name="Alex Example"), experience=entries)


def _entry(
    employer: str, role: str, *, technologies: tuple[str, ...] = (), bullets: tuple[str, ...] = ()
) -> ExperienceEntry:
    return ExperienceEntry(employer=employer, role=role, technologies=technologies, bullets=bullets)


def _techs(*technologies: str) -> CvDocument:
    return _entries(_entry("Example Corp", "Engineer", technologies=technologies))


# --------------------------------------------------------------------------- word boundaries


@pytest.mark.parametrize(
    ("technology", "source"),
    [
        ("Java", "JavaScript"),
        ("SQL", "NoSQL"),
        ("Go", "Google"),
        ("R", "Rust"),
        ("Script", "JavaScript"),
    ],
)
def test_a_word_inside_a_longer_word_is_not_found(technology: str, source: str) -> None:
    doc = _techs(technology)

    assert find_unsupported(doc, f"Alex Example\nExample Corp, Engineer\nTools: {source}") == [
        technology
    ]


@pytest.mark.parametrize("technology", ["C++", "C#", ".NET", "Node.js", "R", "Go", "SQL"])
def test_a_word_with_symbol_edges_is_found_as_written(technology: str) -> None:
    source = "Alex Example\nExample Corp, Engineer\nTools: C++, C#, .NET, Node.js, R, Go, SQL."

    assert find_unsupported(_techs(technology), source) == []


# --------------------------------------------------------------------------- invisible characters


@pytest.mark.parametrize("invisible", ["­", "​", "‌", "‍", "⁠", "﻿"])
def test_invisible_characters_are_dropped(invisible: str) -> None:
    assert normalise(f"Kuber{invisible}netes") == "kubernetes"
    assert (
        find_unsupported(
            _techs("Kubernetes"), f"Alex Example\nExample Corp, Engineer\nKuber{invisible}netes"
        )
        == []
    )


# --------------------------------------------------------------------------- per-entry scope

TWO_ENTRIES = """Alex Example
Lead Architect - Example Corp - 2021 - today
Technologies: Python, Kubernetes
- Designed a retrieval platform.
Data Engineer - Sample GmbH - 2016 - 2020
Technologies: Spark
- Built streaming pipelines.
Skills: Terraform
"""


def _two(first: ExperienceEntry, second: ExperienceEntry) -> CvDocument:
    return _entries(first, second)


def test_each_entry_holds_its_own_bullets_and_technologies() -> None:
    doc = _two(
        _entry(
            "Example Corp",
            "Lead Architect",
            technologies=("Python", "Kubernetes"),
            bullets=("Designed a retrieval platform.",),
        ),
        _entry(
            "Sample GmbH",
            "Data Engineer",
            technologies=("Spark", "Terraform"),  # the last entry runs to the source's end
            bullets=("Built streaming pipelines.",),
        ),
    )

    assert find_unsupported(doc, TWO_ENTRIES) == []


def test_a_bullet_or_technology_moved_to_another_entry_is_unsupported() -> None:
    doc = _two(
        _entry(
            "Example Corp",
            "Lead Architect",
            technologies=("Python", "Spark"),
            bullets=("Designed a retrieval platform.", "Built streaming pipelines."),
        ),
        _entry(
            "Sample GmbH",
            "Data Engineer",
            technologies=("Kubernetes",),
            bullets=("Designed a retrieval platform.",),
        ),
    )

    assert find_unsupported(doc, TWO_ENTRIES) == [
        "Spark",
        "Built streaming pipelines.",
        "Kubernetes",
        "Designed a retrieval platform.",  # found in the first entry, not in the second
    ]


def test_a_repeated_employer_anchors_each_entry_to_its_own_header() -> None:
    source = """Alex Example
Example Corp
Lead Architect, 2021 - today
- Led the platform team.
Example Corp
Engineer, 2018 - 2021
- Wrote the ingestion service.
"""
    faithful = _two(
        _entry("Example Corp", "Lead Architect", bullets=("Led the platform team.",)),
        _entry("Example Corp", "Engineer", bullets=("Wrote the ingestion service.",)),
    )
    swapped = _two(
        _entry("Example Corp", "Lead Architect", bullets=("Wrote the ingestion service.",)),
        _entry("Example Corp", "Engineer", bullets=("Led the platform team.",)),
    )

    assert find_unsupported(faithful, source) == []
    assert find_unsupported(swapped, source) == [
        "Wrote the ingestion service.",
        "Led the platform team.",
    ]


def test_entries_out_of_the_source_order_are_still_located() -> None:
    doc = _two(
        _entry("Sample GmbH", "Data Engineer", bullets=("Built streaming pipelines.",)),
        _entry("Example Corp", "Lead Architect", bullets=("Designed a retrieval platform.",)),
    )

    assert find_unsupported(doc, TWO_ENTRIES) == []


def test_an_entry_without_a_header_is_checked_against_the_whole_source() -> None:
    doc = _two(
        _entry("", "", bullets=("Built streaming pipelines.",)),
        _entry("Unknown Ltd", "Nobody", bullets=("Designed a retrieval platform.",)),
    )

    assert find_unsupported(doc, TWO_ENTRIES) == ["Unknown Ltd", "Nobody"]
