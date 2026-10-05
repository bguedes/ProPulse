"""Story 6.4 on the fake seam: controls in document order, radio and checkbox groups, and the
observed field list the container builds from them."""

from collections.abc import Iterator

import pytest
from fake_browser import FakeLauncher, FakePage, fixture_pages

from companion.driver import DriverStop, FormDriver, _dom
from propulse.domain.ats import AtsType, Confidence, FieldKind, ValueSlot
from propulse.domain.driver import ControlKind, DriverStatus, FormRequest, ObservedForm, WidgetRole
from propulse.domain.observed_fields import observed_target
from tests.fixtures.forms.server import admit_loopback, no_floor

BASE = "http://127.0.0.1:8765"
OBSERVED_AT = "2026-10-05T08:00:00.000Z"
INTERLEAVED = """<!doctype html><html><body><form action="/submitted">
<textarea id="t1" name="t1"></textarea>
<input id="i1" name="i1" type="text">
<select id="s1" name="s1"><option>a</option></select>
<input id="i2" name="i2" type="email">
<textarea id="t2" name="t2"></textarea>
<div role="combobox" aria-label="Town"></div>
<select name="dup"><option>a</option></select><select name="dup"><option>b</option></select>
</form></body></html>"""


@pytest.fixture
def driver() -> Iterator[FormDriver]:
    pages = {**fixture_pages(BASE), f"{BASE}/interleaved.html": INTERLEAVED}
    stop = DriverStop()
    driven = FormDriver(
        admit_loopback,
        launcher=FakeLauncher(lambda: FakePage(pages)),
        stop=stop,
        floor=no_floor,
        poll_seconds=0.01,
    )
    yield driven
    stop.close(timeout=5)
    if driven._worker is not None:
        driven._worker.join(timeout=5)


def _read(driver: FormDriver, page: str) -> ObservedForm:
    form = driver.read_form(FormRequest(url=f"{BASE}/{page}"))
    if driver._worker is not None:
        driver._worker.join(timeout=5)
    assert form.status is DriverStatus.OK
    return form


def test_controls_come_back_in_document_order_with_unchanged_references(
    driver: FormDriver,
) -> None:
    form = _read(driver, "interleaved.html")

    assert [control.kind for control in form.controls] == [
        ControlKind.TEXTAREA,
        ControlKind.TEXT,
        ControlKind.SELECT,
        ControlKind.EMAIL,
        ControlKind.TEXTAREA,
        ControlKind.CUSTOM,
        ControlKind.SELECT,
        ControlKind.SELECT,
    ]
    references = [control.reference for control in form.controls]
    assert references[:5] == [
        "textarea|id|t1",
        "input|id|i1",
        "select|id|s1",
        "input|id|i2",
        "textarea|id|t2",
    ]
    # Positions count per category, as resolve() finds them: the custom widget is custom #0,
    # and the two same-named selects are select #1 and #2.
    assert references[5:] == ["custom|nth|0", "select|nth|1", "select|nth|2"]


def test_a_radio_names_its_group_and_its_legend(driver: FormDriver) -> None:
    form = _read(driver, "greenhouse_like.html")

    radios = [control for control in form.controls if control.kind is ControlKind.RADIO]
    assert {(r.group, r.group_label) for r in radios} == {("arrangement", "Work arrangement")}
    others = [control for control in form.controls if control.kind is ControlKind.TEXT]
    assert all(c.group is None and c.group_label is None for c in others)
    consent = next(c for c in form.controls if c.kind is ControlKind.CHECKBOX)
    assert (consent.group, consent.group_label) == ("consent", None)


def test_an_aria_radiogroup_is_named_through_aria_labelledby(driver: FormDriver) -> None:
    form = _read(driver, "lever_like.html")

    radios = [control for control in form.controls if control.kind is ControlKind.RADIO]
    assert {r.group_label for r in radios} == {"Open to relocating?"}


def test_the_greenhouse_like_form_becomes_the_observed_list(driver: FormDriver) -> None:
    form = _read(driver, "greenhouse_like.html")

    target = observed_target(form, AtsType.GREENHOUSE, OBSERVED_AT)

    assert target.source is Confidence.OBSERVED
    assert all(field.confidence is Confidence.OBSERVED for field in target.fields)
    shown = [(f.label, f.kind, f.char_budget, f.slot, f.required) for f in target.fields]
    assert shown == [
        ("First Name", FieldKind.IDENTITY, 100, ValueSlot.FIRST_NAME, True),
        ("Cover Letter", FieldKind.FILE, 260, None, False),
        ("Last Name", FieldKind.IDENTITY, 100, ValueSlot.LAST_NAME, True),
        ("Describe a system you took to production", FieldKind.OPEN_QUESTION, 1000, None, True),
        ("Email", FieldKind.CONTACT, 255, ValueSlot.EMAIL, True),
        ("Why this team?", FieldKind.OPEN_QUESTION, 500, None, False),
        ("Phone", FieldKind.CONTACT, 255, ValueSlot.PHONE, False),
        ("Salary expectation", FieldKind.FACT, 255, None, False),
        ("Work arrangement", FieldKind.CHOICE, 100, None, True),
        ("Resume/CV", FieldKind.FILE, 260, ValueSlot.CV_FILE, True),
        ("I consent to the processing of my data", FieldKind.CHOICE, 100, None, True),
        ("Source", FieldKind.CHOICE, 100, None, False),
    ]
    arrangement = next(f for f in target.fields if f.label == "Work arrangement")
    assert arrangement.reference == "input|name|arrangement|hybrid"


def test_the_lever_like_form_names_the_unlabelled_and_the_duplicates(driver: FormDriver) -> None:
    form = _read(driver, "lever_like.html")

    target = observed_target(form, AtsType.LEVER, OBSERVED_AT)

    shown = [(f.label, f.kind, f.uncertain) for f in target.fields]
    assert shown == [
        ("Full name", FieldKind.IDENTITY, False),
        ("Link", FieldKind.FACT, False),
        ("Link (2)", FieldKind.FACT, False),
        ("Unlabelled field 1", FieldKind.FACT, True),
        ("Open to relocating?", FieldKind.CHOICE, False),
    ]


def test_the_group_selectors_are_read_only_xpath() -> None:
    assert _dom.ROLE_GROUP.startswith("xpath=")
    assert all(selector.startswith("xpath=self::") for selector in _dom.SELF_OF.values())


# ------------------------------------------------------------------ review folds (6.4)


def test_only_the_application_form_is_read(driver: FormDriver) -> None:
    form = _read(driver, "careers_page.html")

    labels = [control.label for control in form.controls]
    assert labels[:4] == ["Full name", "Email", "Notice period", "Referrer email"]
    for chrome in ("Search jobs", "Accept analytics cookies", "Newsletter email"):
        assert chrome not in labels
    assert form.page_url == f"{BASE}/careers_page.html"


def test_a_prefilled_value_or_an_option_never_becomes_a_label(driver: FormDriver) -> None:
    form = _read(driver, "careers_page.html")

    target = observed_target(form, AtsType.GREENHOUSE, OBSERVED_AT)

    dumped = form.model_dump_json() + target.model_dump_json()
    assert "PREFILLED" not in dumped


def test_the_careers_page_converts_with_its_review_rules(driver: FormDriver) -> None:
    form = _read(driver, "careers_page.html")

    target = observed_target(form, AtsType.GREENHOUSE, OBSERVED_AT)

    assert [(f.label, f.kind, f.slot, f.uncertain) for f in target.fields] == [
        ("Full name", FieldKind.IDENTITY, ValueSlot.FULL_NAME, False),
        ("Email", FieldKind.CONTACT, ValueSlot.EMAIL, False),
        ("Notice period", FieldKind.CHOICE, None, False),
        ("Referrer email", FieldKind.FACT, None, False),
        ("Are you willing to travel?", FieldKind.CHOICE, None, False),
        ("Why do you want to work at GitHub?", FieldKind.OPEN_QUESTION, None, False),
        ("Upload", FieldKind.FILE, ValueSlot.CV_FILE, False),
    ]


def test_custom_widgets_are_read_by_role_in_document_order(driver: FormDriver) -> None:
    form = _read(driver, "custom_widgets.html")

    assert [(c.reference, c.kind, c.widget) for c in form.controls] == [
        ("input|id|name", ControlKind.TEXT, None),
        ("custom|nth|0", ControlKind.CUSTOM, WidgetRole.COMBOBOX),
        ("custom|nth|1", ControlKind.CUSTOM, WidgetRole.EDITABLE),
        ("custom|nth|2", ControlKind.CUSTOM, WidgetRole.RADIO),
        ("custom|nth|3", ControlKind.CUSTOM, WidgetRole.RADIO),
        ("input|name|city", ControlKind.CUSTOM, WidgetRole.COMBOBOX),
    ]
    radios = [c for c in form.controls if c.widget is WidgetRole.RADIO]
    assert {(r.group, r.group_label) for r in radios} == {("remote", "Remote only?")}
    target = observed_target(form, AtsType.ASHBY, OBSERVED_AT)
    assert [(f.label, f.kind) for f in target.fields] == [
        ("Full name", FieldKind.IDENTITY),
        ("Country", FieldKind.CHOICE),
        ("Tell us about a project you led", FieldKind.OPEN_QUESTION),
        ("Remote only?", FieldKind.CHOICE),
        ("City", FieldKind.CHOICE),
    ]


def test_a_file_input_keeps_its_accept_attribute_and_others_none(driver: FormDriver) -> None:
    form = _read(driver, "greenhouse_like.html")

    accepts = {control.label: control.accept for control in form.controls}
    assert accepts["Resume/CV *"] == ".pdf,.doc,.docx"
    assert accepts["Cover Letter"] is None
    assert all(c.accept is None for c in form.controls if c.kind is not ControlKind.FILE)
