"""Story 6.4's additions to the field list: one shape, one source, and the fill by slot."""

import json

import pytest
from pydantic import ValidationError

from propulse.domain.ats import (
    AtsTarget,
    AtsType,
    Confidence,
    ExpectedField,
    FieldKind,
    ValueSlot,
    anticipate,
    with_values,
)
from propulse.domain.cv import CvHeader

OLD_SNAPSHOT_JSON = json.dumps(
    {
        "ats": "greenhouse",
        "recognised": True,
        "source": "anticipated",
        "registry_version": "1",
        "fields": [
            {
                "label": "First name",
                "kind": "identity",
                "char_budget": 100,
                "confidence": "anticipated",
                "uncertain": False,
                "value": "Ada",
            }
        ],
    }
)


def _observed(label: str, kind: FieldKind, slot: ValueSlot | None = None) -> ExpectedField:
    return ExpectedField(
        label=label,
        kind=kind,
        char_budget=100,
        confidence=Confidence.OBSERVED,
        slot=slot,
        required=True,
        reference="input|id|x",
    )


def test_a_snapshot_stored_before_story_6_4_still_loads() -> None:
    target = AtsTarget.model_validate_json(OLD_SNAPSHOT_JSON)
    assert target.observed_host is None and target.observed_at is None
    field = target.fields[0]
    assert (field.required, field.reference, field.slot) == (None, None, None)


def test_a_mixed_list_is_refused() -> None:
    anticipated = anticipate("https://jobs.lever.co/acme/1").fields[0]
    with pytest.raises(ValidationError, match="confidence"):
        AtsTarget(
            ats=AtsType.LEVER,
            recognised=True,
            source=Confidence.OBSERVED,
            fields=(_observed("Why us?", FieldKind.OPEN_QUESTION), anticipated),
            observed_host="jobs.lever.co",
            observed_at="2026-10-05T08:00:00.000Z",
        )
    with pytest.raises(ValidationError, match="confidence"):
        AtsTarget(
            ats=AtsType.LEVER,
            recognised=True,
            fields=(_observed("Why us?", FieldKind.OPEN_QUESTION),),
        )


def test_an_observed_field_is_filled_by_its_slot_not_its_label() -> None:
    target = AtsTarget(
        ats=AtsType.LEVER,
        recognised=True,
        source=Confidence.OBSERVED,
        fields=(
            _observed("Prénom", FieldKind.IDENTITY, ValueSlot.FIRST_NAME),
            _observed("Courriel", FieldKind.CONTACT, ValueSlot.EMAIL),
            _observed("Resume/CV", FieldKind.FILE, ValueSlot.CV_FILE),
            _observed("Salary", FieldKind.FACT),
            _observed("First name", FieldKind.FACT),
        ),
        observed_host="jobs.lever.co",
        observed_at="2026-10-05T08:00:00.000Z",
    )
    header = CvHeader(name="Alex Example", contacts=("alex@example.invalid",))

    filled = with_values(target, header, "C:/cv.docx")

    assert [field.value for field in filled.fields] == [
        "Alex",
        "alex@example.invalid",
        "C:/cv.docx",
        "",
        "",  # observed, no slot: never filled from its label
    ]
    assert filled.source is Confidence.OBSERVED


def test_the_new_kind_and_confidence_exist() -> None:
    assert FieldKind.FACT.value == "fact"
    assert Confidence.OBSERVED.value == "observed"


def test_only_the_cv_file_field_takes_the_cv_path() -> None:
    from propulse.domain.ats import is_cv_file
    from propulse.domain.packages import PackageBlock

    resume = _observed("Resume/CV", FieldKind.FILE, ValueSlot.CV_FILE)
    letter = _observed("Cover Letter", FieldKind.FILE)
    target = AtsTarget(
        ats=AtsType.GREENHOUSE,
        recognised=True,
        source=Confidence.OBSERVED,
        fields=(resume, letter),
        observed_host="boards.greenhouse.io",
        observed_at="2026-10-05T08:00:00.000Z",
    )
    assert is_cv_file(resume) and not is_cv_file(letter)
    assert all(
        is_cv_file(field)
        for field in anticipate("https://boards.greenhouse.io/x").fields
        if field.kind is FieldKind.FILE
    )

    block = PackageBlock.of(target, (), "C:/cv.docx")

    values = {entry.label: entry.value for entry in block.entries}
    assert values["Resume/CV"] == "C:/cv.docx"
    assert values["Cover Letter"] == ""


@pytest.mark.parametrize(
    ("host", "at"),
    [
        (None, "2026-10-05T08:00:00.000Z"),
        ("", "2026-10-05T08:00:00.000Z"),
        ("jobs.lever.co", None),
        ("jobs.lever.co", "2026-10-05 08:00"),
        ("jobs.lever.co", "yesterday"),
    ],
)
def test_an_observed_list_names_its_host_and_an_iso_time(host: str | None, at: str | None) -> None:
    with pytest.raises(ValidationError, match="observed_at"):
        AtsTarget(
            ats=AtsType.LEVER,
            recognised=True,
            source=Confidence.OBSERVED,
            fields=(_observed("Why us?", FieldKind.OPEN_QUESTION),),
            observed_host=host,
            observed_at=at,
        )


def test_an_anticipated_list_has_no_observed_host_or_time() -> None:
    base = anticipate("https://jobs.lever.co/acme/1")
    with pytest.raises(ValidationError, match="anticipated"):
        AtsTarget.model_validate({**base.model_dump(), "observed_host": "jobs.lever.co"})
    with pytest.raises(ValidationError, match="fallback"):
        AtsTarget(
            ats=AtsType.LEVER,
            recognised=True,
            source=Confidence.OBSERVED,
            fields=(),
            observed_host="jobs.lever.co",
            observed_at="2026-10-05T08:00:00Z",
            fallback=True,
        )
    assert AtsTarget.model_validate({**base.model_dump(), "fallback": True}).fallback
