"""Story 9.5: one ``Pré-remplir`` press reads the form, then fills it, or stops for drafting.

The real read, Copy Package freeze, answers-only job, answer book and audited driving service
run over in-memory stores (:class:`~tests.fixtures.package_rig.Rig`); the form driver is a
recording double that also tracks its open windows. No browser opens, no model is called (the
gateway is scripted), and nothing leaves the process.
"""

import ast
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from propulse import observability
from propulse.domain.driver import (
    ControlKind,
    DriverStatus,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedControl,
    ObservedForm,
)
from propulse.domain.jobs import JobStarted
from propulse.domain.llm import LlmRole
from propulse.domain.prefill_press import PrefillStep, PressResult
from propulse.pipeline import prefill_flow
from propulse.pipeline.field_reading import OBSERVED_EVENT
from propulse.pipeline.form_driving import FILLED_EVENT, READ_EVENT
from propulse.pipeline.prefill import PREFILLED_EVENT
from propulse.pipeline.prefill_flow import REQUESTED_EVENT
from propulse.ports.errors import (
    AlreadySubmitted,
    FormNotReadable,
    GenerationRunning,
    NotAdapted,
    OfferNotFound,
    PrefillInProgress,
)
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.answers import drafter, fields_of
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.observed import (
    LEVER_APPLY,
    REAL_QUESTION,
    REAL_SHORT_QUESTION,
    RecordingDriver,
    observed_form,
)
from tests.fixtures.package_rig import Rig
from tests.unit.test_transition_confinement import STATUS_WORDS, _transition_imports

ANSWER = "I took a retrieval platform to production for four business lines."
SHORT = "Because the team ships to production."
NEW_QUESTION = "What would you change in our stack?"
WAIT_S = 5.0


@dataclass
class WindowDriver(RecordingDriver):
    """The recording driver, with its windows counted: a read closes its own before it returns.

    ``log`` names each call in order; ``most_open`` is the most windows ever open at once.
    ``hold_read`` makes a read wait (bounded) until released, to press during it.
    """

    log: list[str] = field(default_factory=list)
    open_windows: int = 0
    most_open: int = 0
    hold_read: threading.Event | None = None
    reading: threading.Event = field(default_factory=threading.Event)

    def _open(self) -> None:
        self.open_windows += 1
        self.most_open = max(self.most_open, self.open_windows)

    def read_form(self, request: FormRequest) -> ObservedForm:
        self.log.append("read")
        self._open()
        self.reading.set()
        if self.hold_read is not None:
            assert self.hold_read.wait(WAIT_S), "the read was never released"
        form = super().read_form(request)
        self.open_windows -= 1  # 6.4: the read's window is closed before it answers
        return form

    def fill_form(self, plan: FillPlan) -> FillResult:
        self.log.append("fill")
        self._open()  # handed over: it stays open with the user
        return super().fill_form(plan)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    driver = WindowDriver(fill_status=DriverStatus.OK)
    built.driver = driver
    built.reader._driving._driver = driver  # type: ignore[attr-defined]
    built.prefill._driving._driver = driver
    with built.client:
        yield built


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _driver(rig: Rig) -> WindowDriver:
    assert isinstance(rig.driver, WindowDriver)
    return rig.driver


def _adapted(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")


def _answered(rig: Rig) -> None:
    """Offer 1 adapted, its form read once, both its questions answered by the user's edits."""
    _adapted(rig)
    assert rig.client.post("/api/offers/1/form/read").json()["data"]["stored"] is True
    rig.answers.edit(1, REAL_QUESTION, ANSWER)
    rig.answers.edit(1, REAL_SHORT_QUESTION, SHORT)
    _driver(rig).log.clear()
    _driver(rig).reads.clear()


def _state(rig: Rig) -> object:
    offer = rig.offers.offers[0]
    return rig.prefill_states.state(offer, rig.field_lists.current(offer))


def test_one_press_reads_then_fills_one_window_at_a_time(rig: Rig) -> None:
    _answered(rig)
    driver = _driver(rig)

    pressed = rig.flow.press(1)

    assert (pressed.step, pressed.result) == (PrefillStep.READ_THEN_FILL, PressResult.FILLED)
    assert driver.log == ["read", "fill"]  # exactly one read_form, then one fill_form
    assert driver.most_open == 1  # never two windows at once
    assert pressed.read is not None and pressed.read.stored is True
    assert pressed.prefill is not None and pressed.prefill.status is DriverStatus.OK
    assert pressed.prefill.handed_over is True and pressed.job is None
    typed = {entry.reference: entry.value for entry in driver.fills[0].entries}
    assert typed["textarea|id|q1"] == ANSWER and typed["input|id|q2"] == SHORT
    assert len(rig.snapshots.rows) == 1
    assert rig.transitions.rows == []


def test_new_questions_are_drafted_alone_then_filled_on_the_second_press(rig: Rig) -> None:
    _adapted(rig)
    driver = _driver(rig)
    adaptations = len(rig.adaptations.rows)
    adapter_calls = rig.gateway.roles().count(LlmRole.CV_ADAPTER)

    pressed = rig.flow.press(1)

    # The read revealed undrafted questions: nothing frozen, nothing filled, a job drafting.
    assert pressed.result is PressResult.DRAFTING and pressed.job is not None
    assert driver.log == ["read"] and driver.fills == []
    assert rig.snapshots.rows == [] and rig.prefills.rows == []
    [job] = [job for job in rig.jobs.jobs.values() if job.id == pressed.job.job_id]
    assert job.scope == "answers"
    assert _state(rig).step is PrefillStep.READ_THEN_FILL  # type: ignore[attr-defined]

    rig.drain()

    # Only the answers were redone: no CV model call, no adaptation row.
    assert rig.gateway.roles().count(LlmRole.CV_ADAPTER) == adapter_calls
    assert len(rig.adaptations.rows) == adaptations
    state = _state(rig)
    assert state.step is PrefillStep.FILL  # type: ignore[attr-defined]
    assert state.review is not None  # type: ignore[attr-defined]
    assert set(state.review.drafted) == {REAL_QUESTION, REAL_SHORT_QUESTION}  # type: ignore[attr-defined]
    assert driver.fills == []  # the fill waits for the user's click

    filled = rig.flow.press(1, step=PrefillStep.FILL)

    assert (filled.step, filled.result) == (PrefillStep.FILL, PressResult.FILLED)
    assert filled.read is None and driver.log == ["read", "fill"]  # no re-read
    assert filled.prefill is not None and filled.prefill.status is DriverStatus.OK
    assert _state(rig).step is PrefillStep.READ_THEN_FILL  # type: ignore[attr-defined]


def _drafted_and_filled(rig: Rig) -> None:
    """Offer 1 adapted; one press drafted its questions, a second filled the form."""
    _adapted(rig)
    rig.flow.press(1)
    rig.drain()
    assert rig.flow.press(1, step=PrefillStep.FILL).result is PressResult.FILLED


def test_a_changed_form_drafts_only_its_new_question(rig: Rig) -> None:
    _drafted_and_filled(rig)
    base = observed_form()
    asked = ObservedControl(
        reference="textarea|id|q3", label=NEW_QUESTION, kind=ControlKind.TEXTAREA
    )
    _driver(rig).form = base.model_copy(update={"controls": (*base.controls, asked)})
    drafter_calls = len([call for call in rig.gateway.calls if call[0] is LlmRole.ANSWER_DRAFTER])

    pressed = rig.flow.press(1)
    rig.drain()

    assert pressed.result is PressResult.DRAFTING
    prompts = [call[1] for call in rig.gateway.calls if call[0] is LlmRole.ANSWER_DRAFTER]
    assert len(prompts) == drafter_calls + 1
    assert fields_of(prompts[-1]) == [NEW_QUESTION]  # the current drafts are kept
    assert _state(rig).review.drafted == (NEW_QUESTION,)  # type: ignore[attr-defined]
    assert len(_driver(rig).fills) == 1  # the first fill only: none for the new question


@pytest.mark.parametrize(
    "status",
    [DriverStatus.LOGIN_REQUIRED, DriverStatus.DRIVER_UNAVAILABLE, DriverStatus.PAGE_ACTED],
)
def test_a_read_that_does_not_end_ok_shows_its_banner_and_fills_nothing(
    rig: Rig, status: DriverStatus
) -> None:
    _answered(rig)
    _driver(rig).form = observed_form(status=status)

    pressed = rig.flow.press(1)

    assert pressed.result is PressResult.READ_STOPPED and pressed.prefill is None
    assert pressed.read is not None and pressed.read.banner is not None
    assert _driver(rig).fills == [] and rig.snapshots.rows == []
    assert pressed.job is None


def test_without_a_package_nothing_opens(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    with pytest.raises(NotAdapted):
        rig.flow.press(1)

    assert _driver(rig).log == []
    assert _state(rig).readiness.value == "not_adapted"  # type: ignore[attr-defined]


def test_refusals_before_the_read_open_nothing(rig: Rig) -> None:
    _answered(rig)
    offer = rig.offers.offers[0]
    rig.jobs.start(offer.id, 1, force=False)

    with pytest.raises(GenerationRunning):
        rig.flow.press(1)

    assert _driver(rig).log == []


def test_a_submitted_application_and_an_unreadable_url_open_nothing(rig: Rig) -> None:
    _answered(rig)
    offer_id = rig.offers.offers[0].id
    application = rig.offers.applications[offer_id]
    rig.offers.applications[offer_id] = application.model_copy(
        update={"status": "submitted_manually"}
    )
    board = rig.add("Other", apply_url="https://www.linkedin.com/jobs/view/42")

    with pytest.raises(AlreadySubmitted):
        rig.flow.press(1)
    with pytest.raises(FormNotReadable):
        rig.flow.press(board)

    assert _driver(rig).log == []


def test_fill_without_a_read_reads_first_never_form_not_read(rig: Rig) -> None:
    _adapted(rig)

    pressed = rig.flow.press(1, step=PrefillStep.FILL)

    assert pressed.step is PrefillStep.READ_THEN_FILL
    assert _driver(rig).log[0] == "read"


def test_fill_against_a_read_older_than_the_advice_reads_again(rig: Rig) -> None:
    _adapted(rig)
    rig.flow.press(1)
    rig.drain()
    assert _state(rig).step is PrefillStep.FILL  # type: ignore[attr-defined]
    later = datetime.now(UTC) + timedelta(days=31)
    rig.prefill_states._clock = lambda: later

    pressed = rig.flow.press(1, step=PrefillStep.FILL)

    assert pressed.step is PrefillStep.READ_THEN_FILL
    assert _driver(rig).log == ["read", "read", "fill"]


def test_a_second_press_during_the_read_is_refused(rig: Rig) -> None:
    _answered(rig)
    driver = _driver(rig)
    driver.hold_read = threading.Event()
    results: list[object] = []
    first = threading.Thread(target=lambda: results.append(rig.flow.press(1)), daemon=True)
    first.start()
    try:
        assert driver.reading.wait(WAIT_S), "the first read never started"
        with pytest.raises(PrefillInProgress):
            rig.flow.press(1)
        with pytest.raises(PrefillInProgress):
            rig.prefill.run(1)
    finally:
        driver.hold_read.set()
        first.join(WAIT_S)
    assert not first.is_alive()
    assert driver.log == ["read", "fill"] and len(results) == 1


def test_one_correlation_entry_names_the_entries_with_ids_statuses_and_counts(
    rig: Rig, sink: RecordingSink
) -> None:
    _answered(rig)

    rig.flow.press(1)

    [requested] = sink.by_event(REQUESTED_EVENT)
    payload = requested.payload or {}
    [read] = sink.by_event(READ_EVENT)[-1:]
    [filled] = sink.by_event(FILLED_EVENT)
    [prefilled] = sink.by_event(PREFILLED_EVENT)
    assert payload["read_entry"] == str(read.id)
    assert payload["filled_entry"] == str(filled.id)
    assert payload["prefilled_entry"] == str(prefilled.id)
    assert (payload["result"], payload["read_status"], payload["fill_status"]) == (
        "filled",
        "ok",
        "ok",
    )
    assert payload["version"] == 1 and payload["read_stored"] is True
    assert requested.actor == "bruno" and requested.status == "filled"
    dumped = requested.model_dump_json()
    for text in (ANSWER, SHORT, REAL_QUESTION, REAL_SHORT_QUESTION, "Full name", LEVER_APPLY):
        assert text not in dumped
    assert all(
        isinstance(value, int | bool) or value is None or len(str(value)) <= 36
        for value in payload.values()
    )


def test_a_drafting_press_names_its_job_and_a_refusal_its_error_type(
    rig: Rig, sink: RecordingSink
) -> None:
    _adapted(rig)

    pressed = rig.flow.press(1)
    rig.jobs.start(rig.offers.offers[0].id, 1, force=False)
    with pytest.raises(GenerationRunning):
        rig.flow.press(1)

    drafting, refused = sink.by_event(REQUESTED_EVENT)
    assert drafting.payload is not None and refused.payload is not None
    assert drafting.payload["job_id"] == str(pressed.job.job_id)  # type: ignore[union-attr]
    assert drafting.payload["result"] == "drafting" and "fill_status" not in drafting.payload
    assert refused.payload["result"] == "refused"
    assert refused.payload["error_type"] == "GenerationRunning"


def test_the_press_reaches_for_no_transition_and_imports_none() -> None:
    """The press composes the read and the fill; it never changes the Application's status."""
    source = Path(prefill_flow.__file__)
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    reached = [
        node
        for node in ast.walk(tree)
        if (isinstance(node, ast.Attribute) and node.attr in STATUS_WORDS)
        or (isinstance(node, ast.Name) and node.id in STATUS_WORDS)
    ]

    assert reached == []
    assert _transition_imports(source) == []


def _failing_drafter(rig: Rig) -> None:
    """The drafter leaves a question out on every attempt: the answers-only job fails."""
    rig.gateway.replies[LlmRole.ANSWER_DRAFTER] = [drafter(skip=frozenset({REAL_SHORT_QUESTION}))]


def test_remplir_never_fills_an_undrafted_question_after_a_failed_drafting(rig: Rig) -> None:
    _adapted(rig)
    _failing_drafter(rig)
    rig.flow.press(1)
    rig.drain()
    state = _state(rig)
    assert state.drafting_failed is True and state.step is PrefillStep.READ_THEN_FILL  # type: ignore[attr-defined]
    rig.gateway.replies[LlmRole.ANSWER_DRAFTER] = [drafter()]

    pressed = rig.flow.press(1, step=PrefillStep.FILL)

    # The failed drafting's read is reused (no new window) and drafted again; nothing filled.
    assert pressed.result is PressResult.DRAFTING and pressed.read is None
    assert _driver(rig).log == ["read"] and _driver(rig).fills == []
    assert len(rig.prefills.drafting) == 2
    assert rig.prefills.drafting[0][1].observed_at == rig.prefills.drafting[1][1].observed_at


def test_the_fill_step_rechecks_the_drafts_before_it_fills(rig: Rig) -> None:
    _adapted(rig)
    rig.flow.press(1)
    rig.drain()
    assert _state(rig).step is PrefillStep.FILL  # type: ignore[attr-defined]
    rig.flow._needs_drafting = lambda offer: True  # a question lost its draft since

    pressed = rig.flow.press(1, step=PrefillStep.FILL)

    assert pressed.result is PressResult.DRAFTING and _driver(rig).fills == []


def test_unrelated_drafts_never_switch_the_step(rig: Rig) -> None:
    _adapted(rig)
    assert rig.client.post("/api/offers/1/form/read").json()["data"]["stored"] is True
    offer = rig.offers.offers[0]
    rig.generation.start(offer.id, scope="answers")  # a 9.2 regeneration, not a press
    rig.drain()

    assert len(rig.drafts.rows) == 1  # drafted after the read, yet not the press's own
    assert _state(rig).step is PrefillStep.READ_THEN_FILL  # type: ignore[attr-defined]


def test_a_later_job_takes_the_review_away(rig: Rig) -> None:
    _adapted(rig)
    rig.flow.press(1)
    rig.drain()
    assert _state(rig).step is PrefillStep.FILL  # type: ignore[attr-defined]
    rig.generation.start(rig.offers.offers[0].id, force=True)  # a full regeneration after it
    rig.drain()

    state = _state(rig)
    assert state.step is PrefillStep.READ_THEN_FILL and state.review is None  # type: ignore[attr-defined]


def test_a_failed_drafting_is_named_and_the_next_press_reuses_the_read(rig: Rig) -> None:
    _adapted(rig)
    _failing_drafter(rig)
    rig.flow.press(1)
    rig.drain()
    brief = rig.client.get("/api/offers/1/brief").json()["data"]
    assert brief["prefill_drafting_failed"] is True and brief["prefill_step"] == "read_then_fill"
    rig.gateway.replies[LlmRole.ANSWER_DRAFTER] = [drafter()]

    again = rig.flow.press(1)
    rig.drain()

    assert again.result is PressResult.DRAFTING and _driver(rig).log == ["read"]
    assert _state(rig).step is PrefillStep.FILL  # type: ignore[attr-defined]


def test_a_requested_read_is_never_reused(rig: Rig) -> None:
    _adapted(rig)
    _failing_drafter(rig)
    rig.flow.press(1)
    rig.drain()
    rig.reader._clock = lambda: datetime.now(UTC) + timedelta(seconds=5)  # a later read
    assert rig.client.post("/api/offers/1/form/read").json()["data"]["stored"] is True  # Relire

    assert _state(rig).drafting_failed is False  # type: ignore[attr-defined]
    rig.flow.press(1)
    assert _driver(rig).log == ["read", "read", "read"]


def test_a_job_of_the_other_scope_in_flight_drafts_nothing_of_its_own(rig: Rig) -> None:
    _adapted(rig)
    offer = rig.offers.offers[0]
    rig.flow._start_answers = lambda offer: JobStarted(
        job_id=uuid4(), created=False, display_no=1, scope="full", joined=True, queued_after=True
    )

    with pytest.raises(GenerationRunning):
        rig.flow.press(1)

    assert rig.prefills.drafting == [] and offer.id is not None


def test_two_presses_with_nothing_changed_reuse_the_version(rig: Rig) -> None:
    _answered(rig)

    first = rig.flow.press(1)
    second = rig.flow.press(1)

    assert first.prefill is not None and second.prefill is not None
    assert first.prefill.package_version == second.prefill.package_version == 1
    assert [row.package_version for row in rig.snapshots.rows] == [1]
    assert len(_driver(rig).fills) == 2


def test_relire_is_refused_while_a_press_runs(rig: Rig) -> None:
    _answered(rig)
    driver = _driver(rig)
    driver.hold_read = threading.Event()
    first = threading.Thread(target=lambda: rig.flow.press(1), daemon=True)
    first.start()
    try:
        assert driver.reading.wait(WAIT_S), "the press's read never started"
        refused = rig.client.post("/api/offers/1/form/read")
    finally:
        driver.hold_read.set()
        first.join(WAIT_S)
    assert not first.is_alive()
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "prefill_in_progress"
    assert driver.log == ["read", "fill"]


def test_a_refused_press_is_still_recorded_once(rig: Rig, sink: RecordingSink) -> None:
    _answered(rig)
    offer = rig.offers.offers[0]

    with rig.prefill.held(offer), pytest.raises(PrefillInProgress):
        rig.flow.press(1)
    with pytest.raises(OfferNotFound):
        rig.flow.press(99)

    busy, unknown = sink.by_event(REQUESTED_EVENT)
    assert (busy.status, busy.payload["error_type"]) == ("refused", "PrefillInProgress")  # type: ignore[index]
    assert busy.offer_id == offer.id
    assert (unknown.status, unknown.payload["error_type"]) == ("refused", "OfferNotFound")  # type: ignore[index]
    assert unknown.offer_id is None


def test_the_correlation_names_the_observed_list_entry(rig: Rig, sink: RecordingSink) -> None:
    _answered(rig)

    rig.flow.press(1)

    [requested] = sink.by_event(REQUESTED_EVENT)
    [observed] = sink.by_event(OBSERVED_EVENT)[-1:]
    assert (requested.payload or {})["observed_entry"] == str(observed.id)


def test_an_unparsable_stored_time_falls_back_with_one_warning(
    rig: Rig, sink: RecordingSink
) -> None:
    _adapted(rig)
    rig.flow.press(1)
    rig.drain()
    application, record = rig.prefills.drafting[-1]
    rig.prefills.drafting = [(application, record.model_copy(update={"at": "not a time"}))]

    state = _state(rig)

    assert state.step is PrefillStep.READ_THEN_FILL and state.review is None  # type: ignore[attr-defined]
    parts = [e.payload["part"] for e in sink.by_event("offer.prefill_state_failed")]  # type: ignore[index]
    assert parts == ["prefill_step"]
    assert rig.client.get("/api/offers/1/brief").status_code == 200
