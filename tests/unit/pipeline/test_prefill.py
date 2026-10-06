"""Story 6.5's operation: freeze first, type from that snapshot alone, then stop.

The real Copy Package freeze, resolver, answer book and audited driving service run over
in-memory stores (:class:`~tests.fixtures.package_rig.Rig`); the form driver is a recording
double. No browser opens and nothing leaves the process.
"""

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from propulse import observability
from propulse.domain.ats import FieldKind
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.driver import (
    ControlKind,
    DeclineReason,
    DriverStatus,
    FillPlan,
    FillResult,
    ObservedControl,
)
from propulse.domain.llm import LlmRole
from propulse.domain.prefill import CvFormat, PlanSkip
from propulse.pipeline.prefill import NOT_RECORDED_EVENT, PREFILLED_EVENT
from propulse.ports.errors import (
    AdaptationRejected,
    AlreadySubmitted,
    CheckEmployerSite,
    ExportFailed,
    FormChanged,
    FormNotRead,
    FormNotReadable,
    GenerationRunning,
    NotAdapted,
    PrefillInProgress,
    StoreError,
    StoreUnavailable,
)
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.observed import LEVER_APPLY, REAL_QUESTION, REAL_SHORT_QUESTION, observed_form
from tests.fixtures.package_rig import Rig

ANSWER = "I took a retrieval platform to production for four business lines."
SHORT = "Because the team ships to production."
HOSTILE = "<script>alert('invented')</script> & led 12 people"
RESUME = ObservedControl(reference="input|id|resume", label="Resume/CV *", kind=ControlKind.FILE)
COVER = ObservedControl(reference="input|id|cover", label="Cover letter", kind=ControlKind.FILE)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _form_with_files() -> Any:  # noqa: ANN401 - an ObservedForm
    base = observed_form()
    return base.model_copy(update={"controls": (*base.controls, RESUME, COVER)})


def _ready(rig: Rig, *, files: bool = True, answered: bool = True) -> None:
    """Offer 1: adapted, its form read, its two questions answered by edits."""
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    if files:
        rig.driver.form = _form_with_files()
    assert rig.client.post("/api/offers/1/form/read").json()["data"]["stored"] is True
    if answered:
        rig.answers.edit(1, REAL_QUESTION, ANSWER)
        rig.answers.edit(1, REAL_SHORT_QUESTION, SHORT)
    rig.driver.fill_status = DriverStatus.OK


def _values(rig: Rig) -> dict[str, str]:
    snapshot = rig.snapshots.rows[-1]
    return {field.label: field.value for field in snapshot.field_list.fields}


def test_an_unfrozen_package_is_frozen_first_then_typed_from_that_snapshot(rig: Rig) -> None:
    _ready(rig)

    outcome = rig.prefill.run(1)

    assert [row.package_version for row in rig.snapshots.rows] == [1]
    assert outcome.package_version == 1 and outcome.status is DriverStatus.OK
    assert outcome.handed_over is True
    snapshot = rig.snapshots.rows[0]
    [plan] = rig.driver.fills
    assert plan.url == LEVER_APPLY
    values = _values(rig)
    typed = {entry.reference: entry.value for entry in plan.entries}
    assert typed["textarea|id|q1"] == values[REAL_QUESTION] == ANSWER
    assert typed["input|id|q2"] == values[REAL_SHORT_QUESTION] == SHORT
    assert typed["input|id|email"] == values["Email"]
    assert typed["input|id|name"] == values["Full name"]
    assert typed["input|id|resume"] == snapshot.docx_host_path
    assert "input|id|cover" not in typed
    skipped = {skip.label: skip.reason for skip in outcome.skipped}
    assert skipped == {
        "Salary expectation": PlanSkip.NO_VALUE,
        "Country": PlanSkip.NO_VALUE,
        "Cover letter": PlanSkip.NOT_A_CV_FILE,
    }
    assert [(c.label, c.reference) for c in outcome.filled][0] == ("Full name", "input|id|name")
    assert rig.prefills.rows == [(snapshot.offer_id, outcome)]


def test_a_frozen_package_whose_content_is_unchanged_is_reused(rig: Rig) -> None:
    _ready(rig)
    assert rig.client.post("/api/offers/1/package").json()["data"]["package_version"] == 1

    outcome = rig.prefill.run(1)

    assert [row.package_version for row in rig.snapshots.rows] == [1]
    assert outcome.package_version == 1
    typed = {entry.reference: entry.value for entry in rig.driver.fills[0].entries}
    assert typed["textarea|id|q1"] == _values(rig)[REAL_QUESTION]


def test_a_live_change_since_the_last_freeze_freezes_the_next_version(rig: Rig) -> None:
    _ready(rig)
    rig.client.post("/api/offers/1/package")
    rig.answers.edit(1, REAL_QUESTION, "A newer answer.")

    outcome = rig.prefill.run(1)

    assert [row.package_version for row in rig.snapshots.rows] == [1, 2]
    assert outcome.package_version == 2
    typed = {entry.reference: entry.value for entry in rig.driver.fills[0].entries}
    assert typed["textarea|id|q1"] == "A newer answer."


def _no_call(rig: Rig) -> None:
    assert rig.driver.fills == []
    assert rig.prefills.rows == []


@pytest.mark.parametrize(
    ("apply_url", "reason"),
    [
        (None, "no_apply_url"),
        ("https://www.linkedin.com/jobs/view/42", "job_board"),
        ("https://careers.example.com/jobs/42", "not_allowlisted"),
    ],
)
def test_an_unreadable_form_is_refused_before_anything(
    rig: Rig, apply_url: str | None, reason: str
) -> None:
    rig.add(apply_url=apply_url)

    with pytest.raises(FormNotReadable) as raised:
        rig.prefill.run(1)

    assert raised.value.reason == reason
    _no_call(rig)
    assert rig.snapshots.rows == []


def test_an_anticipated_list_asks_for_a_read_and_freezes_nothing(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")

    with pytest.raises(FormNotRead):
        rig.prefill.run(1)

    _no_call(rig)
    assert rig.snapshots.rows == [] and rig.exporter.exported == []


def test_not_adapted_is_copy_packages_own_refusal(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.client.post("/api/offers/1/form/read")

    with pytest.raises(NotAdapted):
        rig.prefill.run(1)

    _no_call(rig)


def test_a_running_generation_refuses_and_calls_nothing(rig: Rig) -> None:
    _ready(rig)
    rig.jobs.start(rig.offers.offers[0].id, 1, force=False)

    with pytest.raises(GenerationRunning):
        rig.prefill.run(1)

    _no_call(rig)
    assert rig.snapshots.rows == []


def test_a_rejected_adaptation_refuses_and_calls_nothing(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    doc = adapted_document()
    first, *_ = doc.experience
    hostile = first.model_copy(update={"bullets": (*first.bullets, HOSTILE)})
    rig.gateway.script(doc.model_copy(update={"experience": (hostile,)}))
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CLAIM_EXTRACTOR: [ClaimExtraction()]}
    rig.client.post("/api/offers/1/adapt")
    rig.client.post("/api/offers/1/form/read")

    with pytest.raises(AdaptationRejected):
        rig.prefill.run(1)

    _no_call(rig)


def test_an_export_failure_refuses_and_calls_nothing(rig: Rig) -> None:
    _ready(rig)
    rig.exporter.fail = True

    with pytest.raises(ExportFailed):
        rig.prefill.run(1)

    _no_call(rig)


def test_a_list_with_no_stored_read_is_form_changed_and_types_nothing(rig: Rig) -> None:
    _ready(rig)
    rig.observed.form_of = lambda key, observed_at: None  # type: ignore[method-assign]

    with pytest.raises(FormChanged):
        rig.prefill.run(1)

    _no_call(rig)


def test_a_read_on_another_host_is_form_changed(rig: Rig) -> None:
    _ready(rig)
    stored = rig.observed.rows[-1].form.model_copy(update={"host": "jobs.eu.lever.co"})
    rig.observed.form_of = lambda key, observed_at: stored  # type: ignore[method-assign]

    with pytest.raises(FormChanged):
        rig.prefill.run(1)

    _no_call(rig)


def test_nothing_to_type_calls_no_driver_and_still_records_the_outcome(
    rig: Rig, sink: RecordingSink
) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    kept = ("Salary", "Country", REAL_QUESTION)
    rig.driver.form = observed_form(
        controls=tuple(c for c in observed_form().controls if c.label.startswith(kept))
    )
    rig.client.post("/api/offers/1/form/read")

    outcome = rig.prefill.run(1)

    assert outcome.status is None and outcome.handed_over is False
    assert rig.driver.fills == []
    assert {s.reason for s in outcome.skipped} == {PlanSkip.NO_VALUE}
    assert [o for _, o in rig.prefills.rows] == [outcome]
    entry = sink.by_event(PREFILLED_EVENT)[-1]
    assert entry.status == "not_driven"
    assert entry.payload["filled"] == 0 and entry.payload["skipped"] == 3
    assert "form_driver.filled" not in sink.events()


def test_a_store_failure_is_recorded_and_the_outcome_still_answered(
    rig: Rig, sink: RecordingSink
) -> None:
    _ready(rig)
    rig.prefills.fail_add = True

    outcome = rig.prefill.run(1)

    assert outcome.status is DriverStatus.OK and outcome.handed_over is True
    assert rig.prefills.rows == []
    [failed] = sink.by_event(NOT_RECORDED_EVENT)
    assert failed.level == "error" and failed.payload == {"error_type": "StoreError"}
    assert sink.by_event(PREFILLED_EVENT)[-1].payload["recorded"] is False


def test_the_driver_declines_are_kept_apart_from_the_plans_skips(rig: Rig) -> None:
    _ready(rig)
    rig.driver.decline = frozenset({"input|id|email"})

    outcome = rig.prefill.run(1)

    assert [(c.reference, c.reason) for c in outcome.declined] == [
        ("input|id|email", DeclineReason.CONTROL_CHANGED)
    ]
    assert "input|id|email" not in {c.reference for c in outcome.filled}
    assert all(s.reference != "input|id|email" for s in outcome.skipped)


@pytest.mark.parametrize(
    "status", [DriverStatus.CAPTCHA, DriverStatus.DRIVER_BUSY, DriverStatus.PAGE_ACTED]
)
def test_a_stop_is_recorded_and_not_handed_over(rig: Rig, status: DriverStatus) -> None:
    _ready(rig)
    rig.driver.fill_status = status

    outcome = rig.prefill.run(1)

    assert outcome.status is status and outcome.handed_over is False
    assert [o.status for _, o in rig.prefills.rows] == [status]
    planned = {entry.reference for entry in rig.driver.fills[0].entries}
    assert {item.reference for item in outcome.not_attempted} == planned


def test_a_prefill_writes_no_transition_and_leaves_the_status(rig: Rig) -> None:
    _ready(rig)
    offer_id = rig.offers.offers[0].id

    rig.prefill.run(1)

    assert rig.transitions.rows == []
    assert rig.offers.applications[offer_id].status == "identified"


def test_the_audit_names_counts_never_a_label_or_a_value(
    rig: Rig, sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    _ready(rig)

    rig.prefill.run(1)

    entry = sink.by_event(PREFILLED_EVENT)[-1]
    assert entry.component.value == "package_assembler"
    assert entry.payload == {
        "version": 1,
        "status": "ok",
        "filled": 5,
        "declined": 0,
        "skipped": 3,
        "not_attempted": 0,
        "submit_controls_untouched": 1,
        "handed_over": True,
        "recorded": True,
    }
    dumped = sink.dumps()
    out = capsys.readouterr().out
    for secret in (ANSWER, SHORT):
        assert secret not in dumped and secret not in out
    for field in rig.snapshots.rows[0].field_list.fields:
        # The upload is named by its file name (6.1), which carries the CV's name by design.
        if field.value and field.kind in {FieldKind.CONTACT, FieldKind.OPEN_QUESTION}:
            assert field.value not in out and field.value not in dumped
    assert "form_driver.filled" in sink.events()


def test_states_name_the_readiness_and_the_latest_outcome(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    offer = rig.offers.offers[0]
    target = rig.field_lists.current(offer)
    # Story 9.5: an unread form is no reason any more; no package is.
    assert rig.prefill_states.state(offer, target).readiness.value == "not_adapted"

    _ready_existing(rig)
    offer = rig.offers.offers[0]
    target = rig.field_lists.current(offer)
    state = rig.prefill_states.state(offer, target)
    assert state.readiness.value == "ready" and state.latest is None

    outcome = rig.prefill.run(1)

    assert rig.prefill_states.state(offer, target).latest == outcome
    rig.jobs.start(offer.id, 1, force=False)
    assert rig.prefill_states.state(offer, target).readiness.value == "generation_running"


def _ready_existing(rig: Rig) -> None:
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    rig.driver.form = _form_with_files()
    rig.client.post("/api/offers/1/form/read")
    rig.driver.fill_status = DriverStatus.OK


def test_an_unreadable_latest_is_none_and_recorded(rig: Rig, sink: RecordingSink) -> None:
    _ready(rig)
    rig.prefill.run(1)
    rig.prefills.fail_read = True

    offer = rig.offers.offers[0]
    assert rig.prefill_states.state(offer, rig.field_lists.current(offer)).latest is None
    parts = [entry.payload["part"] for entry in sink.by_event("offer.prefill_state_failed")]
    assert "latest_prefill" in parts  # the step's own reader may record its part too (9.5)


def _reread(rig: Rig, day: int) -> None:
    """Read the form again, later: a new observed list for the same form."""
    rig.reader._clock = lambda: datetime(2026, 10, day, 8, 0, tzinfo=UTC)
    assert rig.client.post("/api/offers/1/form/read").json()["data"]["stored"] is True


def test_a_reread_of_the_same_form_reuses_the_version_on_the_latest_controls(rig: Rig) -> None:
    """Story 9.5: the read is compared by content, so an unchanged re-read reuses the version
    and the fill uses the latest read's own controls."""
    _ready(rig)
    rig.client.post("/api/offers/1/package")
    _reread(rig, 6)

    outcome = rig.prefill.run(1)

    assert [row.package_version for row in rig.snapshots.rows] == [1]
    assert outcome.package_version == 1 and outcome.status is DriverStatus.OK
    again = rig.prefill.run(1)  # no loop: the same read in content, the same version
    assert again.package_version == 1


def test_a_reread_of_a_changed_form_freezes_the_next_version(rig: Rig) -> None:
    _ready(rig)
    rig.client.post("/api/offers/1/package")
    base = rig.driver.form
    extra = ObservedControl(reference="input|id|city", label="City", kind=ControlKind.TEXT)
    rig.driver.form = base.model_copy(update={"controls": (*base.controls, extra)})
    _reread(rig, 6)

    outcome = rig.prefill.run(1)

    assert [row.package_version for row in rig.snapshots.rows] == [1, 2]
    assert outcome.package_version == 2
    latest = rig.observed.rows[-1].target
    assert rig.snapshots.rows[-1].field_list.observed_at == latest.observed_at


def test_a_snapshot_frozen_from_an_anticipated_list_is_refrozen_after_a_read(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    rig.client.post("/api/offers/1/package")
    assert rig.snapshots.rows[0].field_list.source.value == "anticipated"
    rig.driver.form = _form_with_files()
    rig.client.post("/api/offers/1/form/read")
    rig.driver.fill_status = DriverStatus.OK

    outcome = rig.prefill.run(1)

    assert outcome.package_version == 2
    assert rig.snapshots.rows[-1].field_list.source.value == "observed"


def test_a_read_landing_after_the_freeze_is_form_changed_then_pressing_again_works(
    rig: Rig,
) -> None:
    _ready(rig)
    freeze = rig.prefill._freeze

    def freeze_then_reread(ref: object) -> object:
        package = freeze(ref)  # type: ignore[arg-type]
        base = rig.driver.form  # the form changed between the freeze and the fill
        extra = ObservedControl(reference="input|id|city", label="City", kind=ControlKind.TEXT)
        rig.driver.form = base.model_copy(update={"controls": (*base.controls, extra)})
        rig.reader._clock = lambda: datetime(2026, 10, 7, 8, 0, tzinfo=UTC)
        assert rig.reader.read(rig.offers.offers[0]).stored  # the lock is held: not the route
        return package

    rig.prefill._freeze = freeze_then_reread  # type: ignore[assignment]
    with pytest.raises(FormChanged):
        rig.prefill.run(1)
    _no_call(rig)

    rig.prefill._freeze = freeze
    outcome = rig.prefill.run(1)

    assert outcome.package_version == 2 and len(rig.driver.fills) == 1


def test_a_file_changed_on_disk_is_not_uploaded(rig: Rig) -> None:
    _ready(rig)
    rig.exporter.changed = {CvFormat.DOCX}

    outcome = rig.prefill.run(1)

    typed = {entry.reference for entry in rig.driver.fills[0].entries}
    assert "input|id|resume" not in typed
    assert {s.label: s.reason for s in outcome.skipped}["Resume/CV"] is PlanSkip.FILE_CHANGED


def test_a_form_that_takes_pdf_only_gets_the_versions_pdf(rig: Rig) -> None:
    _ready(rig, files=False)
    pdf_only = RESUME.model_copy(update={"accept": "application/pdf"})
    base = observed_form()
    rig.driver.form = base.model_copy(update={"controls": (*base.controls, pdf_only)})
    _reread(rig, 8)

    rig.prefill.run(1)

    typed = {entry.reference: entry.value for entry in rig.driver.fills[0].entries}
    assert typed["input|id|resume"] == rig.snapshots.rows[-1].pdf_host_path


@pytest.mark.parametrize("status", ["submitted_manually", "interview", "rejected"])
def test_a_submitted_application_is_refused_before_anything(rig: Rig, status: str) -> None:
    _ready(rig)
    offer_id = rig.offers.offers[0].id
    application = rig.offers.applications[offer_id]
    rig.offers.applications[offer_id] = application.model_copy(update={"status": status})

    with pytest.raises(AlreadySubmitted):
        rig.prefill.run(1)

    _no_call(rig)
    assert rig.snapshots.rows == []
    offer = rig.offers.offers[0]
    state = rig.prefill_states.state(offer, rig.field_lists.current(offer))
    assert state.readiness.value == "already_submitted"


def test_a_second_press_while_one_runs_is_refused_before_any_freeze(rig: Rig) -> None:
    _ready(rig)
    entered, release = threading.Event(), threading.Event()
    real_fill = rig.driver.fill_form

    def slow_fill(plan: FillPlan) -> FillResult:
        entered.set()
        assert release.wait(10)
        return real_fill(plan)

    rig.driver.fill_form = slow_fill  # type: ignore[method-assign]
    first: list[object] = []
    worker = threading.Thread(target=lambda: first.append(rig.prefill.run(1)))
    worker.start()
    assert entered.wait(10)
    frozen = len(rig.snapshots.rows)
    exported = len(rig.exporter.exported)

    with pytest.raises(PrefillInProgress):
        rig.prefill.run(1)

    assert (len(rig.snapshots.rows), len(rig.exporter.exported)) == (frozen, exported)
    release.set()
    worker.join(10)
    assert len(first) == 1 and len(rig.driver.fills) == 1
    assert rig.prefill.run(1).package_version == 1  # the lock is released after the run


def test_an_unreadable_stored_list_is_store_unavailable_not_unread(rig: Rig) -> None:
    _ready(rig)
    rig.observed.fail = True

    with pytest.raises(StoreUnavailable):
        rig.prefill.run(1)

    _no_call(rig)


def test_a_freeze_past_its_bound_calls_no_driver_and_reports_deadline(rig: Rig) -> None:
    _ready(rig)
    ticks = iter([0.0, 1_000.0])
    rig.prefill._monotonic = lambda: next(ticks)

    outcome = rig.prefill.run(1)

    assert rig.driver.fills == []
    assert outcome.status is DriverStatus.DEADLINE and outcome.handed_over is False
    assert outcome.filled == () and len(outcome.not_attempted) == 5


def test_a_page_acted_fill_blocks_the_next_until_acknowledged_and_audits_it(
    rig: Rig, sink: RecordingSink
) -> None:
    """Story 6.6: the refusal comes before any freeze, and the acknowledgement is audited."""
    _ready(rig)
    rig.driver.fill_status = DriverStatus.PAGE_ACTED
    rig.prefill.run(1)
    frozen = len(rig.snapshots.rows)

    with pytest.raises(CheckEmployerSite):
        rig.prefill.run(1)
    assert len(rig.snapshots.rows) == frozen and len(rig.driver.fills) == 1

    assert rig.prefill.acknowledge(1) is True
    [event] = sink.by_event("application.prefill_site_checked")
    assert event.payload == {"version": 1} and event.actor == "bruno"
    rig.driver.fill_status = DriverStatus.OK
    assert rig.prefill.run(1).status is DriverStatus.OK


def test_an_unreadable_acknowledgement_keeps_the_check_pending(
    rig: Rig, sink: RecordingSink
) -> None:
    _ready(rig)
    rig.driver.fill_status = DriverStatus.PAGE_ACTED
    rig.prefill.run(1)
    offer = rig.offers.offers[0]
    target = rig.field_lists.current(offer)
    rig.prefills.acknowledge(
        rig.prefills.rows[-1][1].application_id, offer_id=offer.id, package_version=1, at="x"
    )
    assert rig.prefill_states.state(offer, target).readiness.value == "ready"

    original = rig.prefills.acknowledged
    rig.prefills.acknowledged = lambda _app: (_ for _ in ()).throw(StoreError("down"))  # type: ignore[method-assign]
    try:
        assert rig.prefill_states.state(offer, target).readiness.value == "check_employer_site"
    finally:
        rig.prefills.acknowledged = original  # type: ignore[method-assign]
    assert sink.by_event("offer.prefill_state_failed")[-1].payload["part"] == "acknowledged"


def test_each_fill_carries_a_fresh_opaque_reference_and_keeps_it_in_its_outcome(
    rig: Rig,
) -> None:
    """Story 9.6: the companion reports the handed-over window under this reference."""
    _ready(rig)

    first = rig.prefill.run(1)
    second = rig.prefill.run(1)

    plans = rig.driver.fills
    assert [plan.fill_ref for plan in plans] == [first.fill_ref, second.fill_ref]
    assert first.fill_ref is not None and second.fill_ref is not None
    assert first.fill_ref != second.fill_ref
    assert len(first.fill_ref) == 32 and first.fill_ref.isalnum()  # random hex: names nothing
    assert [o.fill_ref for _, o in rig.prefills.rows] == [first.fill_ref, second.fill_ref]


def test_a_fill_that_never_reached_the_driver_has_no_reference(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")
    kept = ("Salary", "Country")
    rig.driver.form = observed_form(
        controls=tuple(c for c in observed_form().controls if c.label.startswith(kept))
    )
    rig.client.post("/api/offers/1/form/read")

    outcome = rig.prefill.run(1)

    assert outcome.status is None and outcome.fill_ref is None
