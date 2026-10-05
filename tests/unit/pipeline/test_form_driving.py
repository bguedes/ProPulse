"""Form driving: exactly one audit entry per driver operation, and never a typed value."""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.driver import (
    PAGE_ACTED_NOTICE,
    ControlKind,
    DeclinedControl,
    DeclineReason,
    DriverStatus,
    FilledControl,
    FilledKind,
    FillEntry,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedControl,
    ObservedForm,
    PageAction,
    PageActionKind,
    SubmitControl,
    SubmitKind,
    WallMarker,
)
from propulse.pipeline import form_driving
from propulse.pipeline.form_driving import FILLED_EVENT, READ_EVENT, FormDriving
from tests.fixtures.cv.fakes import RecordingSink

URL = "https://boards.greenhouse.io/acme/jobs/1"
OFFER = UUID("01900000-0000-7000-8000-000000000001")
TYPED_SENTINEL = "TYPED-VALUE-5e1f"
SUBMITS = (
    SubmitControl(label="Submit application", kind=SubmitKind.BUTTON),
    SubmitControl(label="/apply", kind=SubmitKind.FORM_ACTION),
)
PLAN = FillPlan(
    url=URL,
    entries=(
        FillEntry(
            reference="input|id|first_name",
            label="First name",
            kind=ControlKind.TEXT,
            value=TYPED_SENTINEL,
        ),
        FillEntry(
            reference="input|id|consent", label="I agree", kind=ControlKind.CHECKBOX, value="true"
        ),
        FillEntry(
            reference="input|id|password",
            label="Password",
            kind=ControlKind.PASSWORD,
            value=TYPED_SENTINEL,
        ),
    ),
)
FILLED = FillResult(
    host="boards.greenhouse.io",
    status=DriverStatus.OK,
    filled=(
        FilledControl(reference="input|id|first_name", label="First name", kind=FilledKind.TEXT),
        FilledControl(reference="input|id|consent", label="I agree", kind=FilledKind.CHOICE),
    ),
    declined=(
        DeclinedControl(
            reference="input|id|password", label="Password", reason=DeclineReason.CREDENTIAL
        ),
    ),
    submit_controls=SUBMITS,
)


class FakeDriver:
    def __init__(self, form: ObservedForm | None = None, result: FillResult | None = None) -> None:
        self.form = form
        self.result = result

    def read_form(self, request: FormRequest) -> ObservedForm:
        if self.form is None:
            raise RuntimeError(f"broken port {TYPED_SENTINEL}")
        return self.form

    def fill_form(self, plan: FillPlan) -> FillResult:
        if self.result is None:
            raise RuntimeError(f"broken port {TYPED_SENTINEL}")
        return self.result


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def test_a_fill_writes_one_entry_naming_host_touched_declined_and_untouched_submits(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    result = FormDriving(FakeDriver(result=FILLED)).fill_form(PLAN, offer_id=OFFER)

    assert result == FILLED
    [entry] = sink.entries
    assert entry.event == FILLED_EVENT
    assert entry.component is Component.FORM_DRIVER
    assert entry.status == "ok"
    assert entry.actor == "bruno"
    assert entry.offer_id == OFFER
    assert entry.payload == {
        "host": "boards.greenhouse.io",
        "touched": ("First name [input|id|first_name]", "I agree [input|id|consent]"),
        "declined": ("Password [input|id|password]: credential",),
        "submit_controls_untouched": 2,
        "submit_controls_truncated": False,
        "page_actions": (),
        "notice": None,
        "refused_as": None,
        "wall_markers": (),
    }
    assert entry.detail is not None
    assert entry.detail["declined"] == [
        {"reference": "input|id|password", "label": "Password", "reason": "credential"}
    ]
    assert TYPED_SENTINEL not in sink.dumps()
    assert "true" not in str(entry.payload)  # a checked box is audited by label, never its state
    out = capsys.readouterr()
    assert TYPED_SENTINEL not in out.out + out.err


def test_a_read_writes_one_entry_with_the_counts(sink: RecordingSink) -> None:
    form = ObservedForm(
        host="boards.greenhouse.io",
        status=DriverStatus.OK,
        controls=(ObservedControl(reference="input|id|a", label="A", kind=ControlKind.TEXT),),
        submit_controls=SUBMITS,
    )

    FormDriving(FakeDriver(form=form)).read_form(FormRequest(url=URL))

    [entry] = sink.entries
    assert entry.event == READ_EVENT
    assert entry.level == "info"
    assert entry.payload == {
        "host": "boards.greenhouse.io",
        "controls": 1,
        "controls_truncated": False,
        "submit_controls_untouched": 2,
        "submit_controls_truncated": False,
        "refused_as": None,
        "wall_markers": (),
    }


@pytest.mark.parametrize(
    ("status", "level"),
    [
        (DriverStatus.HOST_REFUSED, "warning"),
        (DriverStatus.DRIVER_BUSY, "warning"),
        (DriverStatus.WINDOW_CLOSED, "warning"),
        (DriverStatus.DRIVER_UNAVAILABLE, "error"),
        (DriverStatus.NAVIGATION_FAILED, "error"),
        (DriverStatus.FAILED, "error"),
        (DriverStatus.CAPTCHA, "warning"),
        (DriverStatus.LOGIN_REQUIRED, "warning"),
        (DriverStatus.ACCOUNT_REQUIRED, "warning"),
    ],
)
def test_every_outcome_writes_exactly_one_entry(
    sink: RecordingSink, status: DriverStatus, level: str
) -> None:
    service = FormDriving(
        FakeDriver(
            form=ObservedForm(host="boards.greenhouse.io", status=status),
            result=FillResult(host="boards.greenhouse.io", status=status),
        )
    )

    service.read_form(FormRequest(url=URL))
    service.fill_form(PLAN)

    assert [(e.event, e.status, e.level) for e in sink.entries] == [
        (READ_EVENT, status.value, level),
        (FILLED_EVENT, status.value, level),
    ]


def test_a_port_that_raises_is_audited_as_failed_without_its_message(
    sink: RecordingSink,
) -> None:
    service = FormDriving(FakeDriver())

    form = service.read_form(FormRequest(url=URL))
    result = service.fill_form(PLAN)

    assert form.status is result.status is DriverStatus.FAILED
    assert [(e.event, e.status, e.level) for e in sink.entries] == [
        (READ_EVENT, "failed", "error"),
        (FILLED_EVENT, "failed", "error"),
    ]
    assert all(
        e.payload is not None and e.payload["error_type"] == "RuntimeError" for e in sink.entries
    )
    assert TYPED_SENTINEL not in sink.dumps()


def test_a_long_label_is_cut_and_its_reference_kept_whole(sink: RecordingSink) -> None:
    long_ref = "input|name|" + "n" * 150
    result = FillResult(
        host="h",
        status=DriverStatus.OK,
        filled=(
            FilledControl(reference="input|id|a", label="L" * 450, kind=FilledKind.TEXT),
            FilledControl(
                reference="input|id|cv",
                label="Resume",
                kind=FilledKind.FILE,
                file_name="Ada - CV.pdf",
            ),
            FilledControl(reference=long_ref, label="Long", kind=FilledKind.TEXT),
        ),
    )

    FormDriving(FakeDriver(result=result)).fill_form(PLAN)

    [entry] = sink.entries
    assert entry.payload is not None
    touched = entry.payload["touched"]
    assert isinstance(touched, tuple)
    assert all(isinstance(text, str) and len(text) <= 200 for text in touched)
    assert touched[0] == "L" * (200 - len(" [input|id|a]")) + " [input|id|a]"
    assert touched[1] == "Resume [input|id|cv] (file: Ada - CV.pdf)"
    assert touched[2].startswith("Long [#") and long_ref not in touched[2]
    assert entry.detail is not None
    assert entry.detail["touched"][2]["reference"] == long_ref  # whole, in the audit row


def test_a_page_that_acted_is_audited_with_what_it_did_and_the_notice(
    sink: RecordingSink,
) -> None:
    result = FillResult(
        host="boards.greenhouse.io",
        status=DriverStatus.PAGE_ACTED,
        page_actions=(
            PageAction(kind=PageActionKind.REQUEST, method="POST", host="boards.greenhouse.io"),
        ),
        notice=PAGE_ACTED_NOTICE,
    )

    FormDriving(FakeDriver(result=result)).fill_form(PLAN)

    [entry] = sink.entries
    assert (entry.status, entry.level) == ("page_acted", "error")
    assert entry.payload is not None
    assert entry.payload["page_actions"] == ("request POST boards.greenhouse.io",)
    assert entry.payload["notice"] == PAGE_ACTED_NOTICE


def test_every_status_has_its_level() -> None:
    assert set(form_driving._LEVELS) == set(DriverStatus)
    for status in (
        DriverStatus.JOB_BOARD_REFUSED,
        DriverStatus.CAPTCHA,
        DriverStatus.LOGIN_REQUIRED,
        DriverStatus.ACCOUNT_REQUIRED,
    ):
        assert form_driving._LEVELS[status] == "warning"


def test_a_job_board_refusal_names_the_board_in_one_entry_each(sink: RecordingSink) -> None:
    linkedin = "https://www.linkedin.com/jobs/view/1"
    service = FormDriving(
        FakeDriver(
            form=ObservedForm(
                host="www.linkedin.com",
                status=DriverStatus.JOB_BOARD_REFUSED,
                refused_as="linkedin.com",
            ),
            result=FillResult(
                host="www.linkedin.com",
                status=DriverStatus.JOB_BOARD_REFUSED,
                refused_as="linkedin.com",
            ),
        )
    )

    service.read_form(FormRequest(url=linkedin))
    service.fill_form(FillPlan(url=linkedin, entries=PLAN.entries))

    assert [(e.event, e.status, e.level) for e in sink.entries] == [
        (READ_EVENT, "job_board_refused", "warning"),
        (FILLED_EVENT, "job_board_refused", "warning"),
    ]
    for entry in sink.entries:
        assert entry.payload is not None
        assert entry.payload["host"] == "www.linkedin.com"
        assert entry.payload["refused_as"] == "linkedin.com"
        assert entry.payload["wall_markers"] == ()
    assert TYPED_SENTINEL not in sink.dumps()


def test_a_wall_is_audited_with_its_markers_and_no_page_text(
    sink: RecordingSink, capsys: pytest.CaptureFixture[str]
) -> None:
    markers = (WallMarker.NEW_PASSWORD_FIELD, WallMarker.ACCOUNT_WORDS)
    service = FormDriving(
        FakeDriver(
            form=ObservedForm(
                host="acme.wd5.myworkdayjobs.com",
                status=DriverStatus.ACCOUNT_REQUIRED,
                wall_markers=markers,
            ),
            result=FillResult(
                host="acme.wd5.myworkdayjobs.com",
                status=DriverStatus.CAPTCHA,
                wall_markers=(WallMarker.CHALLENGE_WIDGET,),
            ),
        )
    )

    service.read_form(FormRequest(url=URL), offer_id=OFFER)
    service.fill_form(PLAN, offer_id=OFFER)

    read, filled = sink.entries
    assert read.payload is not None and filled.payload is not None
    assert (read.status, read.payload["wall_markers"]) == (
        "account_required",
        ("new_password_field", "account_words"),
    )
    assert read.payload["refused_as"] is None
    assert (filled.status, filled.payload["wall_markers"]) == ("captcha", ("challenge_widget",))
    assert filled.payload["touched"] == ()
    assert TYPED_SENTINEL not in sink.dumps()
    out = capsys.readouterr()
    assert TYPED_SENTINEL not in out.out + out.err
