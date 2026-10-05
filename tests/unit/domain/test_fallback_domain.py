"""Story 6.6's domain: every status but ``ok`` classified for its banner, the closed remedy
codes, and no partial fill left silent (each field reported exactly once)."""

import json
from uuid import UUID

import pytest

from propulse.domain.ats import AtsTarget, AtsType
from propulse.domain.driver import (
    BROWSER_REMEDY,
    CHANNEL_REMEDY,
    CLIPBOARD_FALLBACK,
    COMPANION_REMEDY,
    FALLBACK_BANNERS,
    MAX_LABEL_LENGTH,
    PAGE_ACTED_NOTICE,
    BannerKind,
    ControlKind,
    DeclinedControl,
    DeclineReason,
    DriverStatus,
    FallbackBanner,
    FilledControl,
    FilledKind,
    FillPlan,
    FillResult,
    ObservedControl,
    ObservedForm,
    PageAction,
    PageActionKind,
    RemedyCode,
    banner_of,
    remedy_code_of,
)
from propulse.domain.observed_fields import observed_target
from propulse.domain.packages import PackageSnapshot
from propulse.domain.prefill import (
    CvFormat,
    PlanSkip,
    PrefillOutcome,
    PrefillPlan,
    PrefillReadiness,
    SkippedField,
    assert_total,
    needs_site_check,
    outcome_of,
    plan_from_snapshot,
    prefill_readiness,
)
from tests.fixtures.adaptation import adapted_document

APPLY = "https://job-boards.greenhouse.io/acme/jobs/7"
AT = "2026-10-05T09:00:00.000Z"
APPLICATION = UUID("00000000-0000-0000-0000-0000000000a1")
OFFER = UUID("00000000-0000-0000-0000-0000000000b1")
DOCX = "C:\\Users\\sam\\ProPulse\\offers\\o\\v1\\CV.docx"

TRANSIENT = {
    DriverStatus.DRIVER_UNAVAILABLE,
    DriverStatus.DRIVER_BUSY,
    DriverStatus.WINDOW_CLOSED,
    DriverStatus.NAVIGATION_FAILED,
    DriverStatus.DEADLINE,
    DriverStatus.FAILED,
}
WALLS = {DriverStatus.CAPTCHA, DriverStatus.LOGIN_REQUIRED, DriverStatus.ACCOUNT_REQUIRED}
EXPECTED = {
    DriverStatus.PAGE_ACTED: (BannerKind.DANGER, False, True),
    **{status: (BannerKind.TRANSIENT, True, True) for status in TRANSIENT},
    **{status: (BannerKind.WALL, False, True) for status in WALLS},
    DriverStatus.FORM_IN_FRAME: (BannerKind.REFUSAL, False, True),
    DriverStatus.NO_FORM: (BannerKind.REFUSAL, False, True),
    DriverStatus.HOST_REFUSED: (BannerKind.REFUSAL, False, True),
    DriverStatus.JOB_BOARD_REFUSED: (BannerKind.REFUSAL, False, True),
}

CONTROLS = (
    ObservedControl(reference="input|id|first", label="First Name *", kind=ControlKind.TEXT),
    ObservedControl(reference="input|id|last", label="Last Name *", kind=ControlKind.TEXT),
    ObservedControl(reference="input|id|email", label="Email *", kind=ControlKind.EMAIL),
    ObservedControl(reference="input|id|phone", label="Phone", kind=ControlKind.TEL),
    ObservedControl(reference="input|id|why", label="Why this team?", kind=ControlKind.TEXT),
    ObservedControl(reference="input|id|salary", label="Salary expectation", kind=ControlKind.TEXT),
    ObservedControl(reference="input|id|resume", label="Resume/CV *", kind=ControlKind.FILE),
)
FORM = ObservedForm(host="job-boards.greenhouse.io", status=DriverStatus.OK, controls=CONTROLS)
VALUES = {
    "First Name": "Sam",
    "Last Name": "Doe",
    "Email": "sam@example.com",
    "Phone": "+33 6 11 11 11 11",
    "Why this team?": "Because it ships.",
    "Resume/CV": DOCX,
}


def _target() -> AtsTarget:
    target = observed_target(FORM, AtsType.GREENHOUSE, AT)
    fields = tuple(
        field.model_copy(update={"value": VALUES.get(field.label, "")}) for field in target.fields
    )
    return target.model_copy(update={"fields": fields})


def _snapshot() -> PackageSnapshot:
    return PackageSnapshot(
        adaptation_run_key="b" * 16,
        target_language="en",
        cv_document=adapted_document(),
        field_list=_target(),
        application_id=APPLICATION,
        offer_id=OFFER,
        package_version=1,
        block="",
        docx_host_path=DOCX,
        docx_hash="h",
        pdf_host_path=DOCX.removesuffix(".docx") + ".pdf",
        pdf_hash="h",
        created_at=AT,
    )


def _assert_total(outcome: PrefillOutcome, snapshot: PackageSnapshot) -> None:
    """Every field of the frozen list appears exactly once across the four lists."""
    reported = [
        *(("ref", item.reference) for item in outcome.filled),
        *(("ref", item.reference) for item in outcome.declined),
        *(("ref", item.reference) for item in outcome.not_attempted),
        *(
            ("ref", item.reference) if item.reference else ("label", item.label)
            for item in outcome.skipped
        ),
    ]
    expected = [
        ("ref", field.reference) if field.reference else ("label", field.label)
        for field in snapshot.field_list.fields
    ]
    assert sorted(reported) == sorted(expected)
    assert len(reported) == len(set(reported))


def test_every_status_but_ok_has_a_banner_and_ok_has_none() -> None:
    assert set(FALLBACK_BANNERS) == CLIPBOARD_FALLBACK
    assert banner_of(DriverStatus.OK) is None
    assert banner_of(None) is None


@pytest.mark.parametrize("status", sorted(CLIPBOARD_FALLBACK))
def test_each_status_has_its_kind_and_affordances(status: DriverStatus) -> None:
    kind, retry, open_page = EXPECTED[status]

    assert banner_of(status) == FallbackBanner(kind=kind, retry=retry, open_page=open_page)


def test_page_acted_is_never_retryable_and_points_to_the_page() -> None:
    banner = FALLBACK_BANNERS[DriverStatus.PAGE_ACTED]

    assert banner.retry is False
    assert banner.kind is BannerKind.DANGER and banner.open_page is True


def test_only_transients_offer_a_retry() -> None:
    retryable = {status for status, banner in FALLBACK_BANNERS.items() if banner.retry}

    assert retryable == TRANSIENT


def test_the_banners_cannot_be_changed() -> None:
    with pytest.raises(TypeError):
        FALLBACK_BANNERS[DriverStatus.PAGE_ACTED] = FALLBACK_BANNERS[DriverStatus.FAILED]  # type: ignore[index]


@pytest.mark.parametrize(
    ("remedy", "code"),
    [
        (BROWSER_REMEDY, RemedyCode.BROWSER_MISSING),
        (CHANNEL_REMEDY, RemedyCode.CHANNEL_INVALID),
        (COMPANION_REMEDY, RemedyCode.COMPANION_DOWN),
        (None, None),
        ("install something else", None),
        ("", None),
    ],
)
def test_a_remedy_becomes_a_closed_code_or_nothing(
    remedy: str | None, code: RemedyCode | None
) -> None:
    assert remedy_code_of(remedy) is code


def test_the_outcome_keeps_the_code_never_the_english_remedy() -> None:
    planned = plan_from_snapshot(_snapshot(), FORM, APPLY, intact=frozenset(CvFormat))
    result = FillResult(host="h", status=DriverStatus.DRIVER_UNAVAILABLE, remedy=BROWSER_REMEDY)

    outcome = outcome_of(APPLICATION, 1, planned, result, AT)

    assert outcome.remedy_code is RemedyCode.BROWSER_MISSING
    dumped = outcome.model_dump_json()
    assert BROWSER_REMEDY not in dumped and "Edge" not in dumped


def _filled(*references: str) -> tuple[FilledControl, ...]:
    return tuple(
        FilledControl(reference=reference, label=reference, kind=FilledKind.TEXT)
        for reference in references
    )


@pytest.mark.parametrize("k", [0, 1, 2, 4])
def test_a_deadline_after_k_entries_lists_every_other_one_as_not_attempted(k: int) -> None:
    snapshot = _snapshot()
    planned = plan_from_snapshot(snapshot, FORM, APPLY, intact=frozenset(CvFormat))
    entries = planned.plan.entries
    assert len(entries) > 4
    result = FillResult(
        host="h",
        status=DriverStatus.DEADLINE,
        filled=_filled(*(entry.reference for entry in entries[:k])),
    )

    outcome = outcome_of(APPLICATION, 1, planned, result, AT)

    assert [item.reference for item in outcome.not_attempted] == [
        entry.reference for entry in entries[k:]
    ]
    _assert_total(outcome, snapshot)
    assert outcome.empty_count == len(entries) - k + len(planned.skipped)


@pytest.mark.parametrize(
    "status", [DriverStatus.WINDOW_CLOSED, DriverStatus.PAGE_ACTED, DriverStatus.FAILED]
)
def test_a_stopped_fill_reports_each_field_exactly_once(status: DriverStatus) -> None:
    snapshot = _snapshot()
    planned = plan_from_snapshot(snapshot, FORM, APPLY, intact=frozenset(CvFormat))
    first, second, *_ = planned.plan.entries
    acted = status is DriverStatus.PAGE_ACTED
    result = FillResult(
        host="h",
        status=status,
        filled=_filled(first.reference),
        declined=(
            DeclinedControl(
                reference=second.reference, label=second.label, reason=DeclineReason.MISSING
            ),
        ),
        page_actions=(PageAction(kind=PageActionKind.NAVIGATION, host="h"),) if acted else (),
        notice=PAGE_ACTED_NOTICE if acted else None,
    )

    outcome = outcome_of(APPLICATION, 1, planned, result, AT)

    _assert_total(outcome, snapshot)
    assert len(outcome.not_attempted) == len(planned.plan.entries) - 2
    assert outcome.banner == FALLBACK_BANNERS[status]  # a failed fill that typed keeps its retry


def test_an_ok_fill_with_declines_and_skips_is_total_and_counts_its_empty_fields() -> None:
    snapshot = _snapshot()
    planned = plan_from_snapshot(snapshot, FORM, APPLY, intact=frozenset(CvFormat))
    first, *rest = planned.plan.entries
    result = FillResult(
        host="h",
        status=DriverStatus.OK,
        filled=_filled(*(entry.reference for entry in rest)),
        declined=(
            DeclinedControl(
                reference=first.reference, label=first.label, reason=DeclineReason.CONTROL_CHANGED
            ),
        ),
    )

    outcome = outcome_of(APPLICATION, 1, planned, result, AT)

    _assert_total(outcome, snapshot)
    assert outcome.banner is None and outcome.not_attempted == ()
    assert outcome.empty_count == 1 + len(planned.skipped)


def test_the_derived_fields_are_dumped_and_ignored_on_load() -> None:
    outcome = PrefillOutcome(
        application_id=APPLICATION,
        package_version=1,
        status=DriverStatus.CAPTCHA,
        skipped=(SkippedField(label="Salary", reason=PlanSkip.NO_VALUE),),
        at=AT,
    )

    dumped = outcome.model_dump(mode="json")

    assert dumped["banner"] == {"kind": "wall", "retry": False, "open_page": True}
    assert dumped["empty_count"] == 1
    assert PrefillOutcome.model_validate(dumped) == outcome
    assert PrefillOutcome.model_validate_json(json.dumps(dumped)) == outcome


def test_an_outcome_stored_before_the_story_loads_with_nothing_unreached() -> None:
    legacy = {
        "application_id": str(APPLICATION),
        "package_version": 2,
        "status": "deadline",
        "filled": [{"reference": "input|id|a", "label": "A", "kind": "text"}],
        "declined": [],
        "skipped": [],
        "submit_controls": [],
        "page_actions": [],
        "wall_markers": [],
        "handed_over": False,
        "at": AT,
    }

    outcome = PrefillOutcome.model_validate_json(json.dumps(legacy))

    assert outcome.not_attempted == () and outcome.remedy_code is None
    assert outcome.empty_count == 0


def test_a_new_outcome_names_each_skip_without_a_reference_once() -> None:
    twice = SkippedField(label="Salary", reason=PlanSkip.NOT_OBSERVED)
    planned = PrefillPlan(FillPlan(url=APPLY), (twice, twice))
    with pytest.raises(ValueError, match="by its label"):
        outcome_of(APPLICATION, 1, planned, None, AT)


def test_a_stored_row_with_a_repeated_unreferenced_label_still_loads() -> None:
    twice = SkippedField(label="Salary", reason=PlanSkip.NOT_OBSERVED)

    outcome = PrefillOutcome(
        application_id=APPLICATION, package_version=1, skipped=(twice, twice), at=AT
    )

    assert PrefillOutcome.model_validate_json(outcome.model_dump_json()) == outcome


def test_labels_cut_at_the_cap_are_made_distinct_in_the_plan() -> None:
    long = "Q" * (MAX_LABEL_LENGTH + 20)
    target = _target()
    fields = (
        target.fields[0].model_copy(update={"label": long + "a", "reference": None}),
        target.fields[1].model_copy(update={"label": long + "b", "reference": None}),
        target.fields[2].model_copy(update={"label": long + "c", "reference": None}),
    )
    snapshot = _snapshot().model_copy(
        update={"field_list": target.model_copy(update={"fields": fields})}
    )

    planned = plan_from_snapshot(snapshot, FORM, APPLY, intact=frozenset(CvFormat))

    labels = [skip.label for skip in planned.skipped]
    assert len(set(labels)) == 3
    assert all(len(label) <= MAX_LABEL_LENGTH for label in labels)
    assert labels[1].endswith(" (2)") and labels[2].endswith(" (3)")
    outcome_of(APPLICATION, 1, planned, None, AT)  # total, each once


def test_an_outcome_must_be_total_over_its_plan() -> None:
    planned = plan_from_snapshot(_snapshot(), FORM, APPLY, intact=frozenset(CvFormat))
    partial = PrefillOutcome(
        application_id=APPLICATION,
        package_version=1,
        status=DriverStatus.DEADLINE,
        skipped=planned.skipped,
        at=AT,
    )
    with pytest.raises(ValueError, match="planned entry"):
        assert_total(partial, planned)
    with pytest.raises(ValueError, match="skips"):
        assert_total(
            partial.model_copy(update={"skipped": ()}),
            PrefillPlan(FillPlan(url=APPLY), planned.skipped),
        )


def test_a_failed_fill_that_reported_nothing_typed_offers_no_retry() -> None:
    planned = plan_from_snapshot(_snapshot(), FORM, APPLY, intact=frozenset(CvFormat))

    outcome = outcome_of(
        APPLICATION, 1, planned, FillResult(host="h", status=DriverStatus.FAILED), AT
    )

    assert outcome.banner is not None and outcome.banner.retry is False
    assert outcome.banner.open_page is True


def test_a_page_acted_fill_waits_for_the_site_check() -> None:
    acted = PrefillOutcome(
        application_id=APPLICATION, package_version=1, status=DriverStatus.PAGE_ACTED, at=AT
    )
    other = acted.model_copy(update={"status": DriverStatus.DEADLINE})

    assert needs_site_check(acted, acknowledged=False) is True
    assert needs_site_check(acted, acknowledged=True) is False
    assert needs_site_check(other, acknowledged=False) is False
    assert needs_site_check(None, acknowledged=False) is False
    flags = {"readable": True, "observed": True, "generating": False, "adapted": True}
    assert prefill_readiness(submitted=False, site_check=True, **flags) is (
        PrefillReadiness.CHECK_EMPLOYER_SITE
    )
    # Marking the application sent ends the block: already_submitted comes first.
    assert prefill_readiness(submitted=True, site_check=True, **flags) is (
        PrefillReadiness.ALREADY_SUBMITTED
    )
