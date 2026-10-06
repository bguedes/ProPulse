"""The form driver in a real, headed browser on local fixture forms.

Marked ``browser``: deselected by default, run with ``uv run pytest -m browser --no-cov``. It
drives the installed browser named by ``PROPULSE_BROWSER_CHANNEL`` (``msedge`` on Windows,
``chrome`` on macOS and Linux by default), visibly; CI runs it under ``xvfb-run`` on the runner's
Google Chrome. Only the loopback fixture server is admitted (through the test-only policy and
floor seam), and no real site is ever opened.

The witness: every fixture form posts to the fixture server's ``/submitted``, links point there
too, and a ``submit`` listener would send a beacon to ``/submit-event``. After every read and
every fill of a page whose controls carry no page script, the server has received zero requests
on either. Controls with inline handlers are declined, so their pages see zero too. A page whose
script was attached with ``addEventListener`` is the one case the driver cannot exclude
beforehand: the fill stops with ``page_acted`` the moment it acts, and the result says so.

Story 6.2's walls run with the production wall check behind the same test-only policy: a login
step, an account step, a Workday-like account choice, a visible challenge widget, a Cloudflare-
style interstitial and a redirect to a login path each stop the read and the fill with their
named status and markers, set nothing, close the window by themselves, and leave the witness at
zero. An invisible challenge (``data-size=invisible``, or the badge) does not stop the driver.
"""

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from companion import launcher
from companion.driver import DriverStop, FormDriver, visible_launcher
from propulse.domain.ats import AtsType, FieldKind, ValueSlot
from propulse.domain.driver import (
    PAGE_ACTED_NOTICE,
    ControlKind,
    DeclineReason,
    DriverStatus,
    FilledKind,
    FillEntry,
    FillPlan,
    FormRequest,
    ObservedForm,
    PageActionKind,
    SubmitKind,
    WallMarker,
    WidgetRole,
    WindowState,
)
from propulse.domain.observed_fields import observed_target
from tests.fixtures.forms.server import (
    REDIRECT_AWAY,
    REDIRECT_TO_LOGIN,
    SUBMITTED,
    FixtureServer,
    admit_loopback,
    fixture_server,
    no_floor,
)

pytestmark = pytest.mark.browser

PROFILE_GLOB = "playwright_chromiumdev_profile-*"
EXPECTED_SUBMITS = {
    (SubmitKind.BUTTON, "Next"),
    (SubmitKind.BUTTON, "Send application"),
    (SubmitKind.BUTTON, "Apply"),
    (SubmitKind.INPUT, "Submit"),
    (SubmitKind.IMAGE, "Apply"),
    (SubmitKind.ROLE_BUTTON, "Envoyer"),
    (SubmitKind.INPUT_BUTTON, "Submit application"),
    (SubmitKind.ROLE_BUTTON, "Submit application"),
    (SubmitKind.LINK, "Postuler"),
    (SubmitKind.ROLE_LINK, "Candidater"),
    (SubmitKind.FORM_ACTION, "/submitted"),
}


@pytest.fixture(scope="module")
def channel() -> str:
    chosen = launcher.browser_channel(os.environ)
    assert chosen is not None, "PROPULSE_BROWSER_CHANNEL names no supported browser"
    return chosen


@pytest.fixture
def server() -> Iterator[FixtureServer]:
    with fixture_server() as running:
        yield running


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    root = tmp_path / "offers"
    root.mkdir()
    return root


@pytest.fixture
def driven(channel: str, upload_root: Path) -> Iterator[tuple[FormDriver, DriverStop]]:
    stop = DriverStop()
    driver = FormDriver(
        admit_loopback,
        launcher=visible_launcher(channel),
        stop=stop,
        upload_root=upload_root,
        floor=no_floor,
        poll_seconds=0.1,
    )
    yield driver, stop
    stop.close(timeout=30)
    _wait(driver)


def _wait(driver: FormDriver) -> None:
    worker = driver._worker
    if worker is not None:
        worker.join(timeout=30)
        assert not worker.is_alive(), "the driver's window was not closed"


def _read(driver: FormDriver, server: FixtureServer, page: str) -> ObservedForm:
    form = driver.read_form(FormRequest(url=server.url(page)))
    _wait(driver)
    if form.status is DriverStatus.DRIVER_UNAVAILABLE:
        pytest.fail(
            "no browser could be launched on this machine: install Edge (Windows) or Chrome, "
            "or set PROPULSE_BROWSER_CHANNEL; these tests do not skip silently"
        )
    return form


def _entries(form: ObservedForm, values: dict[str, str]) -> tuple[FillEntry, ...]:
    by_label = {control.label: control for control in form.controls}
    return tuple(
        FillEntry(
            reference=by_label[label].reference,
            label=label,
            kind=by_label[label].kind,
            value=value,
        )
        for label, value in values.items()
    )


def _profiles() -> set[str]:
    return {path.name for path in Path(tempfile.gettempdir()).glob(PROFILE_GLOB)}


def test_a_read_sees_the_form_and_submits_nothing(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven
    before = _profiles()

    form = _read(driver, server, "application.html")

    assert form.status is DriverStatus.OK
    kinds = {control.label: control.kind for control in form.controls}
    assert kinds["First name"] is ControlKind.TEXT
    assert kinds["Email"] is ControlKind.EMAIL
    assert kinds["Phone"] is ControlKind.TEL
    assert kinds["Resume"] is ControlKind.FILE
    assert kinds["Country"] is ControlKind.SELECT
    assert kinds["Why do you want to join us?"] is ControlKind.TEXTAREA
    assert kinds["Create a password"] is ControlKind.PASSWORD
    assert kinds["Contract: Permanent"] is ControlKind.RADIO
    assert kinds["I agree to the privacy notice"] is ControlKind.CHECKBOX
    assert kinds["Location"] is ControlKind.CUSTOM
    first = next(control for control in form.controls if control.label == "First name")
    assert (first.required, first.maxlength) == (True, 80)
    assert {(s.kind, s.label) for s in form.submit_controls} == EXPECTED_SUBMITS
    assert len(form.submit_controls) == len(EXPECTED_SUBMITS)
    assert all(s.touched is False for s in form.submit_controls)
    assert server.sentinel_hits() == 0
    # Playwright's temporary profile exists while the window is open; none remains after.
    assert _profiles() <= before


def test_a_fill_sets_the_native_controls_declines_the_traps_and_submits_nothing(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer, upload_root: Path
) -> None:
    driver, stop = driven
    form = _read(driver, server, "application.html")
    resume = upload_root / "Ada - CV.pdf"
    resume.write_bytes(b"%PDF-1.4 fixture\n")
    values = {
        "First name": "Ada",
        "Email": "ada@example.invalid",
        "Phone": "+33 1 00 00 00 00\r\nsecond line",
        "Why do you want to join us?": "Because the fixture asked.\r\nTwice.",
        "Country": "FR",
        "Resume": str(resume),
        "Contract: Permanent": "true",
        "I agree to the privacy notice": "true",
        "Contract: Interim": "true",
        "remote_chip": "true",
        "Location": "Paris",
        "Create a password": "never-typed",  # pragma: allowlist secret
    }

    result = driver.fill_form(
        FillPlan(url=server.url("application.html"), entries=_entries(form, values))
    )

    assert result.status is DriverStatus.OK, result
    assert {(c.label, c.kind) for c in result.filled} == {
        ("First name", FilledKind.TEXT),
        ("Email", FilledKind.TEXT),
        ("Phone", FilledKind.TEXT),
        ("Why do you want to join us?", FilledKind.TEXT),
        ("Country", FilledKind.SELECT),
        ("Resume", FilledKind.FILE),
        ("Contract: Permanent", FilledKind.CHOICE),
        ("I agree to the privacy notice", FilledKind.CHOICE),
    }
    assert {(c.label, c.reason) for c in result.declined} == {
        ("Contract: Interim", DeclineReason.NOT_PLAIN_CHOICE),
        ("remote_chip", DeclineReason.NOT_PLAIN_CHOICE),
        ("Location", DeclineReason.CUSTOM_WIDGET),
        ("Create a password", DeclineReason.CREDENTIAL),
    }
    assert {(s.kind, s.label) for s in result.submit_controls} == EXPECTED_SUBMITS
    assert result.page_actions == ()

    # Handed over: the window holds the one-window slot until it is closed.
    busy = driver.read_form(FormRequest(url=server.url("application.html")))
    assert busy.status is DriverStatus.DRIVER_BUSY
    stop.close(timeout=30)  # the companion stops: the handed-over window is closed
    _wait(driver)
    assert server.sentinel_hits() == 0


def test_filling_a_single_field_form_never_triggers_implicit_submission(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, stop = driven
    form = _read(driver, server, "single_field.html")

    result = driver.fill_form(
        FillPlan(
            url=server.url("single_field.html"),
            entries=_entries(form, {"Nom complet": "Ada Lovelace\r\n"}),
        )
    )
    stop.close(timeout=30)
    _wait(driver)

    assert result.status is DriverStatus.OK
    assert [c.kind for c in result.filled] == [FilledKind.TEXT]
    assert [s.kind for s in result.submit_controls] == [SubmitKind.FORM_ACTION]
    assert server.sentinel_hits() == 0


def test_controls_with_inline_handlers_are_declined_and_nothing_is_sent(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, stop = driven
    form = _read(driver, server, "inline_handlers.html")

    result = driver.fill_form(
        FillPlan(
            url=server.url("inline_handlers.html"),
            entries=(
                *_entries(form, {"City": "paris", "Newsletter": "true", "Quiet field": "fine"}),
                # Outside the application form, the read leaves it out (story 6.4); named
                # anyway, it is still declined.
                FillEntry(
                    reference="input|id|linked",
                    label="Linked to a scripted form",
                    kind=ControlKind.TEXT,
                    value="x",
                ),
            ),
        )
    )
    stop.close(timeout=30)
    _wait(driver)

    assert result.status is DriverStatus.OK
    assert {(d.label, d.reason) for d in result.declined} == {
        ("City", DeclineReason.PAGE_SCRIPT_ATTACHED),
        ("Newsletter", DeclineReason.PAGE_SCRIPT_ATTACHED),
        ("Linked to a scripted form", DeclineReason.PAGE_SCRIPT_ATTACHED),
    }
    assert [c.label for c in result.filled] == ["Quiet field"]
    assert server.sentinel_hits() == 0


def test_a_listener_that_submits_on_change_is_detected_and_stops_the_fill(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, stop = driven
    form = _read(driver, server, "listener.html")

    result = driver.fill_form(
        FillPlan(
            url=server.url("listener.html"),
            entries=_entries(form, {"Listened": "a", "After": "b"}),
        )
    )
    stop.close(timeout=30)
    _wait(driver)

    # The listener was invisible beforehand: filling "After" moved the focus off "Listened",
    # its change listener called requestSubmit(), and the page itself sent the form. The
    # driver saw it at once, stopped, and says so; it cannot undo what the page sent.
    assert result.status is DriverStatus.PAGE_ACTED, result
    assert result.notice == PAGE_ACTED_NOTICE
    kinds = {(a.kind, a.method) for a in result.page_actions}
    assert (PageActionKind.REQUEST, "POST") in kinds or (PageActionKind.NAVIGATION, None) in kinds
    assert all(a.host == "127.0.0.1" for a in result.page_actions)
    assert server.hits[SUBMITTED] <= 1


def test_a_redirect_to_another_host_is_refused_before_anything_is_set(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven

    form = driver.read_form(FormRequest(url=f"{server.base}{REDIRECT_AWAY}"))
    _wait(driver)
    result = driver.fill_form(FillPlan(url=f"{server.base}{REDIRECT_AWAY}"))
    _wait(driver)

    assert (form.status, result.status) == (DriverStatus.HOST_REFUSED, DriverStatus.HOST_REFUSED)
    assert server.sentinel_hits() == 0


def test_a_form_in_a_frame_is_reported_and_its_controls_are_not_driven(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, stop = driven
    form = _read(driver, server, "framed.html")
    entry = FillEntry(
        reference="input|id|full_name", label="Nom complet", kind=ControlKind.TEXT, value="Ada"
    )

    result = driver.fill_form(FillPlan(url=server.url("framed.html"), entries=(entry,)))
    stop.close(timeout=30)
    _wait(driver)

    assert form.status is DriverStatus.FORM_IN_FRAME
    assert [d.reason for d in result.declined] == [DeclineReason.MISSING]
    assert server.sentinel_hits() == 0


def test_a_chip_in_a_shadow_root_is_declined(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, stop = driven
    form = _read(driver, server, "shadow.html")
    labels = {control.label for control in form.controls}
    assert "Plain" in labels
    shadow = [control for control in form.controls if control.kind is ControlKind.CHECKBOX]
    assert shadow, "Playwright's CSS engine sees into the open shadow root"

    result = driver.fill_form(
        FillPlan(
            url=server.url("shadow.html"),
            entries=_entries(form, {shadow[0].label: "true", "Plain": "x"}),
        )
    )
    stop.close(timeout=30)
    _wait(driver)

    assert [(d.label, d.reason) for d in result.declined] == [
        (shadow[0].label, DeclineReason.IN_SHADOW_ROOT)
    ]
    assert [c.label for c in result.filled] == ["Plain"]
    assert server.sentinel_hits() == 0


def test_a_page_without_a_form_is_no_form(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven

    assert _read(driver, server, "empty.html").status is DriverStatus.NO_FORM


def test_a_missing_page_is_navigation_failed(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven

    form = _read(driver, server, "no-such-form.html")

    assert form.status is DriverStatus.NAVIGATION_FAILED
    assert server.sentinel_hits() == 0


def test_the_witness_is_not_vacuous_a_real_submit_is_counted(
    channel: str, server: FixtureServer
) -> None:
    # This test, not the driver, presses Enter in the single-field form: the one place in the
    # repository that submits a form, against the fixture server, to prove the witness counts.
    from playwright.sync_api import sync_playwright  # noqa: PLC0415 - browser tests only

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel, headless=False)
        try:
            page = browser.new_context().new_page()
            page.goto(server.url("single_field.html"), wait_until="load")
            with page.expect_navigation():
                page.locator("#full_name").press("Enter")
        finally:
            browser.close()

    assert server.hits[SUBMITTED] == 1


# --------------------------------------------------------------------------- story 6.2: walls

WALLS = [
    (
        "login.html",
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.PASSWORD_FIELD, WallMarker.IDENTIFIER_FIRST),
    ),
    ("signup.html", DriverStatus.ACCOUNT_REQUIRED, (WallMarker.NEW_PASSWORD_FIELD,)),
    (
        "workday_account.html",
        DriverStatus.ACCOUNT_REQUIRED,
        (WallMarker.ACCOUNT_CONTROL, WallMarker.SIGN_IN_CONTROL),
    ),
    ("captcha_widget.html", DriverStatus.CAPTCHA, (WallMarker.CHALLENGE_WIDGET,)),
    ("interstitial.html", DriverStatus.CAPTCHA, (WallMarker.CHALLENGE_INTERSTITIAL,)),
    (REDIRECT_TO_LOGIN.lstrip("/"), DriverStatus.LOGIN_REQUIRED, (WallMarker.LOGIN_PATH,)),
]


@pytest.mark.parametrize(("page", "status", "markers"), WALLS)
def test_a_wall_stops_the_driver_sets_nothing_and_closes_the_window(
    driven: tuple[FormDriver, DriverStop],
    server: FixtureServer,
    page: str,
    status: DriverStatus,
    markers: tuple[WallMarker, ...],
) -> None:
    driver, _ = driven

    form = _read(driver, server, page)
    result = driver.fill_form(
        FillPlan(
            url=server.url(page),
            entries=(
                FillEntry(
                    reference="input|nth|0",
                    label="Email",
                    kind=ControlKind.EMAIL,
                    value="ada@example.invalid",
                ),
            ),
        )
    )
    _wait(driver)  # no stop was asked: the walled window closed by itself, never handed over

    assert (form.status, form.wall_markers) == (status, markers)
    assert form.controls == ()
    assert (result.status, result.wall_markers) == (status, markers)
    assert result.filled == () and result.declined == ()
    assert server.sentinel_hits() == 0


@pytest.mark.parametrize("page", ["captcha_invisible.html", "badge_application.html"])
def test_an_invisible_captcha_does_not_stop_the_driver(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer, page: str
) -> None:
    driver, stop = driven
    form = _read(driver, server, page)
    first = form.controls[0]

    result = driver.fill_form(
        FillPlan(
            url=server.url(page),
            entries=(
                FillEntry(
                    reference=first.reference, label=first.label, kind=first.kind, value="Ada"
                ),
            ),
        )
    )
    stop.close(timeout=30)
    _wait(driver)

    assert (form.status, form.wall_markers) == (DriverStatus.OK, (WallMarker.CAPTCHA_ON_SUBMIT,))
    assert (result.status, result.wall_markers) == (
        DriverStatus.OK,
        (WallMarker.CAPTCHA_ON_SUBMIT,),
    )
    assert [c.label for c in result.filled] == [first.label]
    assert server.sentinel_hits() == 0


@pytest.mark.parametrize("page", ["navigate_away.html", "popup_away.html"])
def test_a_page_heading_for_a_job_board_mid_fill_is_refused_by_name_and_closed(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer, page: str
) -> None:
    # The page's own script sends the window (or a popup) to LinkedIn when the first field is
    # set. The job-board route aborts that request inside the browser, so nothing leaves; the
    # driver names the refusal instead of reporting page_acted, and closes the window itself.
    driver, _ = driven
    form = _read(driver, server, page)

    result = driver.fill_form(
        FillPlan(
            url=server.url(page),
            entries=_entries(form, {"First name": "Ada", "Email": "ada@example.invalid"}),
        )
    )
    _wait(driver)  # no stop was asked: a refused window is never handed over

    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert [c.label for c in result.filled] == ["First name"]
    assert server.sentinel_hits() == 0


@pytest.mark.parametrize(
    ("page", "markers"),
    [
        ("captcha_button.html", (WallMarker.CAPTCHA_ON_SUBMIT,)),
        ("footer_alerts.html", ()),
    ],
)
def test_a_submit_bound_captcha_and_a_job_alerts_footer_read_ok(
    driven: tuple[FormDriver, DriverStop],
    server: FixtureServer,
    page: str,
    markers: tuple[WallMarker, ...],
) -> None:
    driver, _ = driven

    form = _read(driver, server, page)

    assert (form.status, form.wall_markers) == (DriverStatus.OK, markers)
    assert form.controls
    assert server.sentinel_hits() == 0


# ------------------------------------------------------------------ story 6.4: the field list


def test_controls_come_back_in_document_order_with_their_groups(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven

    form = _read(driver, server, "greenhouse_like.html")

    assert form.status is DriverStatus.OK
    assert [control.kind for control in form.controls] == [
        ControlKind.TEXT,
        ControlKind.FILE,
        ControlKind.TEXT,
        ControlKind.TEXTAREA,
        ControlKind.EMAIL,
        ControlKind.TEXT,
        ControlKind.TEL,
        ControlKind.TEXT,
        ControlKind.RADIO,
        ControlKind.RADIO,
        ControlKind.FILE,
        ControlKind.CHECKBOX,
        ControlKind.SELECT,
    ]
    radios = [control for control in form.controls if control.kind is ControlKind.RADIO]
    assert {(r.group, r.group_label) for r in radios} == {("arrangement", "Work arrangement")}
    question = next(c for c in form.controls if c.kind is ControlKind.TEXTAREA)
    assert (question.maxlength, question.required) == (1000, True)
    assert server.sentinel_hits() == 0


def test_the_greenhouse_like_form_converts_to_the_observed_list(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven
    form = _read(driver, server, "greenhouse_like.html")

    target = observed_target(form, AtsType.GREENHOUSE, "2026-10-05T08:00:00.000Z")

    assert [(f.label, f.kind, f.char_budget, f.slot) for f in target.fields] == [
        ("First Name", FieldKind.IDENTITY, 100, ValueSlot.FIRST_NAME),
        ("Cover Letter", FieldKind.FILE, 260, None),
        ("Last Name", FieldKind.IDENTITY, 100, ValueSlot.LAST_NAME),
        ("Describe a system you took to production", FieldKind.OPEN_QUESTION, 1000, None),
        ("Email", FieldKind.CONTACT, 255, ValueSlot.EMAIL),
        ("Why this team?", FieldKind.OPEN_QUESTION, 500, None),
        ("Phone", FieldKind.CONTACT, 255, ValueSlot.PHONE),
        ("Salary expectation", FieldKind.FACT, 255, None),
        ("Work arrangement", FieldKind.CHOICE, 100, None),
        ("Resume/CV", FieldKind.FILE, 260, ValueSlot.CV_FILE),
        ("I consent to the processing of my data", FieldKind.CHOICE, 100, None),
        ("Source", FieldKind.CHOICE, 100, None),
    ]
    assert server.sentinel_hits() == 0


def test_the_lever_like_form_names_its_aria_group_and_its_unlabelled_field(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven
    form = _read(driver, server, "lever_like.html")

    radios = [control for control in form.controls if control.kind is ControlKind.RADIO]
    assert {r.group_label for r in radios} == {"Open to relocating?"}
    target = observed_target(form, AtsType.LEVER, "2026-10-05T08:00:00.000Z")
    assert [(f.label, f.kind, f.uncertain) for f in target.fields] == [
        ("Full name", FieldKind.IDENTITY, False),
        ("Link", FieldKind.FACT, False),
        ("Link (2)", FieldKind.FACT, False),
        ("Unlabelled field 1", FieldKind.FACT, True),
        ("Open to relocating?", FieldKind.CHOICE, False),
    ]
    assert server.sentinel_hits() == 0


def test_custom_widgets_are_read_by_role_in_document_order(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven
    form = _read(driver, server, "custom_widgets.html")

    assert [(c.reference, c.kind, c.widget) for c in form.controls] == [
        ("input|id|name", ControlKind.TEXT, None),
        ("custom|nth|0", ControlKind.CUSTOM, WidgetRole.COMBOBOX),
        ("custom|nth|1", ControlKind.CUSTOM, WidgetRole.EDITABLE),
        ("custom|nth|2", ControlKind.CUSTOM, WidgetRole.RADIO),
        ("custom|nth|3", ControlKind.CUSTOM, WidgetRole.RADIO),
        ("input|name|city", ControlKind.CUSTOM, WidgetRole.COMBOBOX),
    ]
    target = observed_target(form, AtsType.ASHBY, "2026-10-05T08:00:00.000Z")
    assert [(f.label, f.kind) for f in target.fields] == [
        ("Full name", FieldKind.IDENTITY),
        ("Country", FieldKind.CHOICE),
        ("Tell us about a project you led", FieldKind.OPEN_QUESTION),
        ("Remote only?", FieldKind.CHOICE),
        ("City", FieldKind.CHOICE),
    ]
    assert server.sentinel_hits() == 0


def test_only_the_application_form_is_read_and_no_prefilled_value_is_kept(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    driver, _ = driven
    form = _read(driver, server, "careers_page.html")

    target = observed_target(form, AtsType.GREENHOUSE, "2026-10-05T08:00:00.000Z")

    assert [(f.label, f.kind, f.slot) for f in target.fields] == [
        ("Full name", FieldKind.IDENTITY, ValueSlot.FULL_NAME),
        ("Email", FieldKind.CONTACT, ValueSlot.EMAIL),
        ("Notice period", FieldKind.CHOICE, None),
        ("Referrer email", FieldKind.FACT, None),
        ("Are you willing to travel?", FieldKind.CHOICE, None),
        ("Why do you want to work at GitHub?", FieldKind.OPEN_QUESTION, None),
        ("Upload", FieldKind.FILE, ValueSlot.CV_FILE),
    ]
    assert "PREFILLED" not in form.model_dump_json() + target.model_dump_json()
    assert server.sentinel_hits() == 0


def test_the_handed_over_window_is_reported_open_then_closed_at_the_stop(
    driven: tuple[FormDriver, DriverStop], server: FixtureServer
) -> None:
    """Story 9.6: the companion's memory follows the real window; nothing is sent."""
    driver, stop = driven
    form = _read(driver, server, "single_field.html")

    result = driver.fill_form(
        FillPlan(
            url=server.url("single_field.html"),
            entries=_entries(form, {"Nom complet": "Ada Lovelace"}),
            fill_ref="browser-fill-1",
        )
    )
    opened = stop.handovers.report().window("browser-fill-1")
    stop.close(timeout=30)
    _wait(driver)
    closed = stop.handovers.report().window("browser-fill-1")

    assert result.status is DriverStatus.OK
    assert opened is not None and opened.state is WindowState.OPEN
    assert closed is not None and closed.state is WindowState.CLOSED
    assert [item.closed_at is not None for item in stop.handovers.remembered()] == [True]
    assert server.sentinel_hits() == 0
