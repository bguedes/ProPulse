"""Story 6.5's domain: the plan built from a snapshot alone, its exact threshold, its outcome."""

import re
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from propulse.adapters.driver.client import DRIVER_TIMEOUT_SECONDS
from propulse.domain.ats import (
    AtsTarget,
    AtsType,
    ExpectedField,
    FieldKind,
    ValueSlot,
    anticipate,
)
from propulse.domain.driver import (
    MAX_ENTRIES,
    MAX_LABEL_LENGTH,
    ControlKind,
    DriverStatus,
    ObservedControl,
    ObservedForm,
    WidgetRole,
)
from propulse.domain.observed_fields import observed_target
from propulse.domain.packages import PackageSnapshot
from propulse.domain.prefill import (
    DRIVER_BOUND_SECONDS,
    FREEZE_BOUND_SECONDS,
    PREFILL_BOUND_SECONDS,
    CvFormat,
    PlanSkip,
    PrefillOutcome,
    PrefillReadiness,
    accepted_format,
    compatible,
    parses,
    plan_from_snapshot,
    prefill_readiness,
    same_label,
)
from propulse.domain.prefill_press import PRESS_BOUND_SECONDS
from tests.fixtures.adaptation import adapted_document

ALL = frozenset(CvFormat)

APPLY = "https://job-boards.greenhouse.io/acme/jobs/42"
AT = "2026-10-05T08:00:00.000Z"
DOCX = "C:\\Users\\alex\\ProPulse\\offers\\o\\v3\\Alex Example - CV.docx"
PDF = DOCX.removesuffix(".docx") + ".pdf"
APPLICATION = UUID("00000000-0000-0000-0000-00000000000a")
OFFER = UUID("00000000-0000-0000-0000-00000000000b")
ANSWER = "I took a retrieval platform to production for 4 000 users."
SHORT_ANSWER = "Because the team ships."


def _control(
    reference: str, label: str, kind: ControlKind, *, maxlength: int | None = None
) -> ObservedControl:
    return ObservedControl(reference=reference, label=label, kind=kind, maxlength=maxlength)


CONTROLS = (
    _control("input|id|first_name", "First Name *", ControlKind.TEXT),
    _control("input|id|cover_letter", "Cover Letter", ControlKind.FILE),
    _control("input|id|last_name", "Last Name *", ControlKind.TEXT),
    _control(
        "textarea|id|q1",
        "Describe a system you took to production *",
        ControlKind.TEXTAREA,
        maxlength=1000,
    ),
    _control("input|id|email", "Email *", ControlKind.EMAIL),
    _control("input|id|q2", "Why this team?", ControlKind.TEXT),
    _control("input|id|phone", "Phone", ControlKind.TEL),
    _control("input|id|salary", "Salary expectation", ControlKind.TEXT),
    ObservedControl(
        reference="input|name|arrangement|0",
        label="Hybrid",
        kind=ControlKind.RADIO,
        group="arrangement",
        group_label="Work arrangement",
    ),
    _control("input|id|resume", "Resume/CV *", ControlKind.FILE),
    _control("select|id|source", "Source", ControlKind.SELECT),
)
FORM = ObservedForm(host="job-boards.greenhouse.io", status=DriverStatus.OK, controls=CONTROLS)
VALUES = {
    "First Name": "Alex",
    "Last Name": "Example",
    "Email": "alex@example.com",
    "Phone": "+33 6 00 00 00 00",
    "Describe a system you took to production": ANSWER,
    "Why this team?": SHORT_ANSWER,
    "Resume/CV": DOCX,
}


def _target(form: ObservedForm = FORM, values: dict[str, str] | None = None) -> AtsTarget:
    target = observed_target(form, AtsType.GREENHOUSE, AT)
    chosen = VALUES if values is None else values
    fields = tuple(
        field.model_copy(update={"value": chosen.get(field.label, "")}) for field in target.fields
    )
    return target.model_copy(update={"fields": fields})


def _snapshot(field_list: AtsTarget, docx: str = DOCX) -> PackageSnapshot:
    return PackageSnapshot(
        adaptation_run_key="a" * 16,
        target_language="en",
        cv_document=adapted_document(),
        field_list=field_list,
        application_id=APPLICATION,
        offer_id=OFFER,
        package_version=3,
        block="",
        docx_host_path=docx,
        docx_hash="h",
        pdf_host_path=docx.removesuffix(".docx") + ".pdf",
        pdf_hash="h",
        created_at=AT,
    )


def _skips(field_list: AtsTarget, form: ObservedForm = FORM) -> dict[str, PlanSkip]:
    planned = plan_from_snapshot(_snapshot(field_list), form, APPLY, intact=ALL)
    return {skip.label: skip.reason for skip in planned.skipped}


def test_mapped_fields_are_planned_in_order_with_the_snapshots_values_byte_for_byte() -> None:
    snapshot = _snapshot(_target())

    planned = plan_from_snapshot(snapshot, FORM, APPLY, intact=ALL)

    assert planned.plan.url == APPLY
    assert [(e.label, e.kind, e.value) for e in planned.plan.entries] == [
        ("First Name *", ControlKind.TEXT, "Alex"),
        ("Last Name *", ControlKind.TEXT, "Example"),
        ("Describe a system you took to production *", ControlKind.TEXTAREA, ANSWER),
        ("Email *", ControlKind.EMAIL, "alex@example.com"),
        ("Why this team?", ControlKind.TEXT, SHORT_ANSWER),
        ("Phone", ControlKind.TEL, "+33 6 00 00 00 00"),
        ("Resume/CV *", ControlKind.FILE, DOCX),
    ]
    by_field = {f.label: f.value for f in snapshot.field_list.fields}
    for entry in planned.plan.entries:
        if entry.kind is not ControlKind.FILE:
            assert entry.value in by_field.values()
    assert {(s.label, s.reason) for s in planned.skipped} == {
        ("Cover Letter", PlanSkip.NOT_A_CV_FILE),
        ("Salary expectation", PlanSkip.NO_VALUE),
        ("Work arrangement", PlanSkip.NO_VALUE),
        ("Source", PlanSkip.NO_VALUE),
    }


def test_the_cv_file_takes_the_snapshots_docx_path_not_the_fields_value() -> None:
    values = {**VALUES, "Resume/CV": "C:\\elsewhere\\other.pdf"}

    planned = plan_from_snapshot(_snapshot(_target(values=values)), FORM, APPLY, intact=ALL)

    files = [e.value for e in planned.plan.entries if e.kind is ControlKind.FILE]
    assert files == [DOCX]


def test_an_anticipated_list_is_never_planned() -> None:
    target = anticipate(APPLY)

    planned = plan_from_snapshot(_snapshot(target), FORM, APPLY, intact=ALL)

    assert planned.plan.entries == ()
    assert {s.reason for s in planned.skipped} == {PlanSkip.NOT_OBSERVED}
    assert len(planned.skipped) == len(target.fields)


def _with(field_list: AtsTarget, name: str, **update: Any) -> AtsTarget:  # noqa: ANN401
    fields = tuple(
        field.model_copy(update=update) if field.label == name else field
        for field in field_list.fields
    )
    return field_list.model_copy(update={"fields": fields})


@pytest.mark.parametrize(
    ("label", "update", "reason"),
    [
        ("Email", {"reference": None}, PlanSkip.NOT_MAPPED),
        ("Email", {"reference": "input|id|gone"}, PlanSkip.NOT_MAPPED),
        ("Email", {"label": "E-mail"}, PlanSkip.NOT_MAPPED),
        ("Email", {"kind": FieldKind.FILE}, PlanSkip.NOT_A_CV_FILE),
        ("Phone", {"value": ""}, PlanSkip.NO_VALUE),
        ("Phone", {"value": "   "}, PlanSkip.NO_VALUE),
        ("Why this team?", {"value": "First line.\nSecond line."}, PlanSkip.MULTILINE_VALUE),
        ("Why this team?", {"value": "First line.\u2028Second."}, PlanSkip.MULTILINE_VALUE),
        ("Describe a system you took to production", {"value": "x" * 1001}, PlanSkip.OVER_BUDGET),
        ("Salary expectation", {"value": "90k"}, PlanSkip.NO_VALUE),
        ("First Name", {"uncertain": True}, PlanSkip.UNLABELLED),
    ],
)
def test_below_the_threshold_a_field_is_left_out_with_its_reason(
    label: str, update: dict[str, Any], reason: PlanSkip
) -> None:
    changed = _with(_target(), label, **update)
    shown = update.get("label", label)

    planned = plan_from_snapshot(_snapshot(changed), FORM, APPLY, intact=ALL)

    assert {s.label: s.reason for s in planned.skipped}[shown] == reason
    assert shown not in {e.label for e in planned.plan.entries}


def test_a_multiline_answer_goes_into_a_text_area_unchanged() -> None:
    answer = "First paragraph.\r\nSecond paragraph."
    values = {**VALUES, "Describe a system you took to production": answer}

    planned = plan_from_snapshot(_snapshot(_target(values=values)), FORM, APPLY, intact=ALL)

    typed = {e.reference: e.value for e in planned.plan.entries}
    assert typed["textarea|id|q1"] == answer


def test_a_value_exactly_at_the_budget_is_typed() -> None:
    values = {**VALUES, "Describe a system you took to production": "y" * 1000}

    planned = plan_from_snapshot(_snapshot(_target(values=values)), FORM, APPLY, intact=ALL)

    assert "textarea|id|q1" in {e.reference for e in planned.plan.entries}


def test_a_mismatched_control_kind_is_not_mapped() -> None:
    changed = tuple(
        control.model_copy(update={"kind": ControlKind.SELECT})
        if control.reference == "input|id|phone"
        else control
        for control in CONTROLS
    )
    form = FORM.model_copy(update={"controls": changed})

    assert _skips(_target(), form)["Phone"] is PlanSkip.NOT_MAPPED


def test_a_control_relabelled_since_the_list_is_not_mapped() -> None:
    changed = tuple(
        control.model_copy(update={"label": "Mobile phone"})
        if control.reference == "input|id|phone"
        else control
        for control in CONTROLS
    )
    form = FORM.model_copy(update={"controls": changed})

    assert _skips(_target(), form)["Phone"] is PlanSkip.NOT_MAPPED


def test_a_duplicate_label_matches_its_own_control_through_the_suffix() -> None:
    controls = (
        _control("input|id|a", "Website", ControlKind.URL),
        _control("input|id|b", "Website", ControlKind.URL),
    )
    form = ObservedForm(host="jobs.lever.co", status=DriverStatus.OK, controls=controls)
    target = _target(form, {"Website": "https://a.example", "Website (2)": "https://b.example"})
    assert [f.label for f in target.fields] == ["Website", "Website (2)"]

    planned = plan_from_snapshot(_snapshot(target), form, APPLY, intact=ALL)

    assert [(e.reference, e.label, e.value) for e in planned.plan.entries] == [
        ("input|id|a", "Website", "https://a.example"),
        ("input|id|b", "Website", "https://b.example"),
    ]


@pytest.mark.parametrize(
    ("control", "field", "expected"),
    [
        ("Phone *", "Phone", True),
        ("Phone", "Phone (2)", True),
        ("Phone", "Phone (12)", True),
        ("Phone", "Phone (x)", False),
        ("Phone", "Phon", False),
        ("Phone", " (2)", False),
        ("", "Unlabelled field 1", False),
        ("x" * 600, "x" * (MAX_LABEL_LENGTH - 4) + " (2)", True),
    ],
)
def test_the_label_match_is_exact_apart_from_the_duplicate_suffix(
    control: str, field: str, expected: bool
) -> None:
    assert same_label(control, field) is expected


@pytest.mark.parametrize(
    ("field", "slot", "allowed"),
    [
        (FieldKind.IDENTITY, ValueSlot.FIRST_NAME, {ControlKind.TEXT}),
        (FieldKind.LINK, ValueSlot.LINKEDIN, {ControlKind.URL, ControlKind.TEXT}),
        (FieldKind.LINK, None, {ControlKind.URL, ControlKind.TEXT}),
        (FieldKind.CONTACT, ValueSlot.EMAIL, {ControlKind.EMAIL, ControlKind.TEXT}),
        (
            FieldKind.CONTACT,
            ValueSlot.PHONE,
            {ControlKind.TEL, ControlKind.TEXT, ControlKind.NUMBER},
        ),
        (FieldKind.CONTACT, None, {ControlKind.TEXT}),
        (FieldKind.OPEN_QUESTION, None, {ControlKind.TEXT, ControlKind.TEXTAREA}),
        (FieldKind.FILE, ValueSlot.CV_FILE, {ControlKind.FILE}),
        (FieldKind.CHOICE, None, set()),
        (FieldKind.FACT, None, set()),
    ],
)
def test_each_field_goes_only_into_its_controls(
    field: FieldKind, slot: ValueSlot | None, allowed: set[ControlKind]
) -> None:
    accepted = {control for control in ControlKind if compatible(control, field, slot=slot)}

    assert accepted == allowed


def test_an_open_question_may_go_into_a_custom_textbox_only_among_widgets() -> None:
    assert compatible(ControlKind.CUSTOM, FieldKind.OPEN_QUESTION, widget=WidgetRole.TEXTBOX)
    assert compatible(ControlKind.CUSTOM, FieldKind.OPEN_QUESTION, widget=WidgetRole.EDITABLE)
    assert not compatible(ControlKind.CUSTOM, FieldKind.OPEN_QUESTION, widget=WidgetRole.COMBOBOX)
    assert not compatible(ControlKind.CUSTOM, FieldKind.IDENTITY, widget=WidgetRole.TEXTBOX)


@pytest.mark.parametrize(
    ("control", "value", "expected"),
    [
        (ControlKind.NUMBER, "42", True),
        (ControlKind.NUMBER, "-3.5", True),
        (ControlKind.NUMBER, "+33 6 00 00 00 00", False),
        (ControlKind.DATE, "2026-10-05", True),
        (ControlKind.DATE, "05/10/2026", False),
        (ControlKind.TEXT, "anything", True),
    ],
)
def test_number_and_date_controls_take_only_values_that_parse(
    control: ControlKind, value: str, expected: bool
) -> None:
    assert parses(control, value) is expected


def test_a_phone_bound_for_a_number_input_is_a_kind_mismatch() -> None:
    changed = tuple(
        c.model_copy(update={"kind": ControlKind.NUMBER}) if c.reference == "input|id|phone" else c
        for c in CONTROLS
    )
    form = FORM.model_copy(update={"controls": changed})

    assert _skips(_target(), form)["Phone"] is PlanSkip.KIND_MISMATCH


def test_a_maxlength_of_zero_is_a_limit() -> None:
    changed = tuple(
        c.model_copy(update={"maxlength": 0}) if c.reference == "input|id|phone" else c
        for c in CONTROLS
    )
    form = FORM.model_copy(update={"controls": changed})

    assert _skips(_target(), form)["Phone"] is PlanSkip.OVER_BUDGET


@pytest.mark.parametrize(
    ("accept", "chosen"),
    [
        (None, DOCX),
        (".pdf,.doc,.docx", DOCX),
        ("application/pdf", PDF),
        (".PDF", PDF),
        ("*/*", DOCX),
    ],
)
def test_the_cv_goes_in_the_format_the_input_accepts(accept: str | None, chosen: str) -> None:
    form = _with_accept(accept)

    planned = plan_from_snapshot(_snapshot(_target(form)), form, APPLY, intact=ALL)

    files = [e.value for e in planned.plan.entries if e.kind is ControlKind.FILE]
    assert files == [chosen]


def test_an_input_that_accepts_neither_file_is_skipped() -> None:
    form = _with_accept(".txt,image/*")

    assert _skips(_target(form), form)["Resume/CV"] is PlanSkip.FILE_TYPE_NOT_ACCEPTED


@pytest.mark.parametrize(
    ("accept", "intact"),
    [(None, {CvFormat.PDF}), ("application/pdf", {CvFormat.DOCX}), (None, set())],
)
def test_a_file_whose_hash_changed_is_skipped(accept: str | None, intact: set[CvFormat]) -> None:
    form = _with_accept(accept)

    planned = plan_from_snapshot(_snapshot(_target(form)), form, APPLY, intact=intact)

    reasons = {s.label: s.reason for s in planned.skipped}
    assert reasons["Resume/CV"] is PlanSkip.FILE_CHANGED


def _with_accept(accept: str | None) -> ObservedForm:
    changed = tuple(
        c.model_copy(update={"accept": accept}) if c.reference == "input|id|resume" else c
        for c in CONTROLS
    )
    return FORM.model_copy(update={"controls": changed})


@pytest.mark.parametrize(
    ("accept", "expected"),
    [(None, CvFormat.DOCX), ("", CvFormat.DOCX), (".pdf", CvFormat.PDF), (".png", None)],
)
def test_accepted_format(accept: str | None, expected: CvFormat | None) -> None:
    assert accepted_format(accept) is expected


def test_entries_past_the_plan_cap_are_skipped_plan_full() -> None:
    controls = tuple(
        ObservedControl(reference=f"input|id|w{n}", label=f"Website {n}", kind=ControlKind.URL)
        for n in range(MAX_ENTRIES + 2)
    )
    form = ObservedForm(host="jobs.lever.co", status=DriverStatus.OK, controls=controls)
    values = {f"Website {n}": f"https://example.com/{n}" for n in range(MAX_ENTRIES + 2)}
    target = _target(form, values)

    planned = plan_from_snapshot(_snapshot(target), form, APPLY, intact=ALL)

    assert len(planned.plan.entries) == MAX_ENTRIES
    assert [(s.label, s.reason) for s in planned.skipped] == [
        (f"Website {MAX_ENTRIES}", PlanSkip.PLAN_FULL),
        (f"Website {MAX_ENTRIES + 1}", PlanSkip.PLAN_FULL),
    ]


def test_live_changes_after_the_inputs_are_built_do_not_reach_the_plan() -> None:
    snapshot = _snapshot(_target())
    first = plan_from_snapshot(snapshot, FORM, APPLY, intact=ALL)
    live = _with(_target(), "Why this team?", value="A live edit made later.")
    assert live != snapshot.field_list

    again = plan_from_snapshot(snapshot, FORM, APPLY, intact=ALL)

    assert again == first


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        (
            {"submitted": False, "readable": False, "generating": True, "adapted": False},
            PrefillReadiness.FORM_NOT_READABLE,
        ),
        (
            {"submitted": False, "readable": True, "generating": True, "adapted": True},
            PrefillReadiness.GENERATION_RUNNING,
        ),
        (
            {"submitted": False, "readable": True, "generating": False, "adapted": False},
            PrefillReadiness.NOT_ADAPTED,
        ),
        (
            {"submitted": False, "readable": True, "generating": False, "adapted": True},
            PrefillReadiness.READY,
        ),
    ],
)
def test_readiness_names_what_to_do_first(
    flags: dict[str, bool], expected: PrefillReadiness
) -> None:
    assert prefill_readiness(**flags) is expected
    assert (
        prefill_readiness(submitted=True, readable=False, generating=True, adapted=False)
        is PrefillReadiness.ALREADY_SUBMITTED
    )


def test_an_unread_form_is_no_reason_any_more() -> None:
    """Story 9.5: the press reads the form first, so ``form_not_read`` cannot be reached."""
    assert "form_not_read" not in {reason.value for reason in PrefillReadiness}
    assert (
        prefill_readiness(submitted=False, readable=True, generating=False, adapted=True)
        is PrefillReadiness.READY
    )


def test_the_bound_covers_the_freeze_the_driver_and_a_margin() -> None:
    assert PREFILL_BOUND_SECONDS == FREEZE_BOUND_SECONDS + DRIVER_BOUND_SECONDS + 10.0
    assert DRIVER_BOUND_SECONDS == DRIVER_TIMEOUT_SECONDS


def test_an_outcome_time_must_be_utc_with_a_z() -> None:
    with pytest.raises(ValueError):
        PrefillOutcome(application_id=APPLICATION, package_version=1, at="2026-10-05 08:00")


def test_a_skipped_field_keeps_a_long_label_within_the_cap() -> None:
    long = ExpectedField(
        label="L" * 900, kind=FieldKind.FACT, char_budget=10, reference="input|id|x"
    )
    target = AtsTarget(ats=AtsType.UNKNOWN, recognised=False, fields=(long,))

    planned = plan_from_snapshot(_snapshot(target), FORM, APPLY, intact=ALL)

    assert len(planned.skipped[0].label) == MAX_LABEL_LENGTH


def test_the_apps_timeout_is_derived_from_the_server_bound_and_above_it() -> None:
    source = (Path(__file__).resolve().parents[3] / "frontend/src/api/prefill.ts").read_text(
        encoding="utf-8"
    )
    bound = re.search(r"PREFILL_SERVER_BOUND_S = (\d+);", source)
    margin = re.search(r"PREFILL_TIMEOUT_MS = \(PREFILL_SERVER_BOUND_S \+ (\d+)\) \* 1000;", source)

    assert bound is not None and margin is not None
    assert int(bound.group(1)) == PRESS_BOUND_SECONDS  # story 9.5: the read, then the fill
    assert int(margin.group(1)) > 0
