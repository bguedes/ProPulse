"""The form driver on a fake Playwright seam: what it reads, what it sets, what it never touches."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fake_browser import Call, El, FakeLauncher, FakePage, FakeRequest, fixture_pages
from playwright.sync_api import Error as PlaywrightError

from companion.driver import (
    REFUSE_ALL,
    DriverStop,
    FormDriver,
    _dom,
    _driver,
    _launch,
    _walls,
    visible_launcher,
)
from companion.driver._driver import HANDED_OVER_CLOSING
from companion.driver._refs import css_string, decode, encode
from propulse.domain.driver import (
    BROWSER_REMEDY,
    CHANNEL_REMEDY,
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
)
from tests.fixtures.forms.server import admit_loopback, no_floor

BASE = "http://127.0.0.1:8765"
APPLICATION = f"{BASE}/application.html"
SINGLE = f"{BASE}/single_field.html"
EXPECTED_SUBMITS = [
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
]


class Pages:
    """Hands out fake pages over the fixture forms, keeping each one for the test to inspect."""

    def __init__(self, extra: dict[str, str] | None = None, **options: Any) -> None:  # noqa: ANN401
        self.options = options
        self.extra = extra or {}
        self.made: list[FakePage] = []
        self.prepare: list[Any] = []

    def __call__(self) -> FakePage:
        page = FakePage({**fixture_pages(BASE), **self.extra}, **self.options)
        for step in self.prepare:
            step(page)
        self.made.append(page)
        return page


@contextmanager
def driving(
    pages: Pages | None = None,
    *,
    upload_root: Path | None = None,
    **launcher_options: Any,  # noqa: ANN401 - the fake launcher's options
) -> Iterator[tuple[FormDriver, FakeLauncher, Pages, DriverStop]]:
    pages = pages or Pages()
    launcher = FakeLauncher(pages, **launcher_options)
    stop = DriverStop()
    driver = FormDriver(
        admit_loopback,
        launcher=launcher,
        stop=stop,
        upload_root=upload_root,
        floor=no_floor,
        poll_seconds=0.01,
    )
    try:
        yield driver, launcher, pages, stop
    finally:
        stop.close(timeout=5)
        _join(driver)


def _join(driver: FormDriver) -> None:
    worker = driver._worker
    if worker is not None:
        worker.join(timeout=5)
        assert not worker.is_alive()


def _read(driver: FormDriver, url: str = APPLICATION) -> ObservedForm:
    form = driver.read_form(FormRequest(url=url))
    _join(driver)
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


def _entry(form: ObservedForm, reference: str, value: str) -> FillEntry:
    """An entry for ``reference``, with the read's label and kind when the read listed it."""
    seen = {control.reference: control for control in form.controls}
    control = seen.get(reference)
    label, kind = ("", ControlKind.OTHER) if control is None else (control.label, control.kind)
    return FillEntry(reference=reference, label=label, kind=kind, value=value)


# --------------------------------------------------------------------------- read_form


def test_read_lists_every_control_with_label_kind_required_and_maxlength() -> None:
    with driving() as (driver, launcher, _, _):
        form = _read(driver)

    assert form.status is DriverStatus.OK
    assert form.host == "127.0.0.1"
    kinds = {control.label: control.kind for control in form.controls}
    assert kinds == {
        "First name": ControlKind.TEXT,
        "Email": ControlKind.EMAIL,
        "Phone": ControlKind.TEL,
        "Resume": ControlKind.FILE,
        "Create a password": ControlKind.PASSWORD,
        "Contract: Permanent": ControlKind.RADIO,
        "Contract: Freelance": ControlKind.RADIO,
        "Contract: Interim": ControlKind.RADIO,
        "I agree to the privacy notice": ControlKind.CHECKBOX,
        "remote_chip": ControlKind.CHECKBOX,
        "Why do you want to join us?": ControlKind.TEXTAREA,
        "Country": ControlKind.SELECT,
        "Location": ControlKind.CUSTOM,
    }
    by_label = {control.label: control for control in form.controls}
    assert by_label["First name"].required is True
    assert by_label["First name"].maxlength == 80
    assert by_label["Why do you want to join us?"].maxlength == 1000
    assert by_label["Phone"].required is False
    assert by_label["Phone"].maxlength is None
    assert (form.controls_truncated, form.submit_controls_truncated) == (False, False)
    assert len(launcher.browsers) == 1


def test_read_enumerates_every_submit_like_shape_as_untouched() -> None:
    with driving() as (driver, _, pages, _):
        form = _read(driver)

    assert [(s.kind, s.label) for s in form.submit_controls] == EXPECTED_SUBMITS
    assert all(control.touched is False for control in form.submit_controls)
    assert pages.made[0].calls == []  # a read sets nothing


def test_read_closes_its_window_and_releases_the_slot() -> None:
    with driving() as (driver, launcher, _, _):
        _read(driver)
        second = _read(driver)

        assert second.status is DriverStatus.OK
        [(options, context)] = launcher.browsers[0].contexts
        assert options == {"accept_downloads": False}  # fresh, non-persistent, no downloads
        assert context.closed
        assert launcher.browsers[0].closed.is_set()
        assert len(launcher.browsers) == 2  # a new browser per operation


def test_each_operation_runs_on_its_own_non_daemon_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemons: list[bool] = []
    real = threading.Thread.__init__

    def recording(self: threading.Thread, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        real(self, *args, **kwargs)
        if self.name == "propulse-form-driver":
            daemons.append(self.daemon)

    monkeypatch.setattr(threading.Thread, "__init__", recording)
    with driving() as (driver, launcher, _, _):
        _read(driver)
        _read(driver)

    assert launcher.threads == ["propulse-form-driver", "propulse-form-driver"]
    assert daemons == [False, False]


def test_references_resolve_by_id_by_name_and_value_by_position() -> None:
    with driving() as (driver, _, _, _):
        refs = {c.label: c.reference for c in _read(driver).controls}

    assert refs["First name"] == encode("input", "id", "first_name")
    assert refs["Phone"] == encode("input", "name", "phone")
    assert refs["Contract: Freelance"] == encode("input", "name", "contract", "freelance")
    assert refs["Location"] == encode("custom", "nth", "0")


def test_an_oversized_or_unprintable_identifier_falls_back_to_the_position() -> None:
    long_id = "x" * 1100
    html = (
        f'<form action="/submitted"><input id="{long_id}" name="{long_id}" type="text">'
        '<input id="a&#10;b" type="text"></form>'
    )
    with driving(Pages({f"{BASE}/odd.html": html})) as (driver, _, _, _):
        form = _read(driver, f"{BASE}/odd.html")

    assert [c.reference for c in form.controls] == [
        encode("input", "nth", "0"),
        encode("input", "nth", "1"),
    ]


def test_a_selector_error_on_one_control_falls_back_to_its_position(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = _dom.attribute_selector

    def refusing(tag: str, how: str, values: tuple[str, ...]) -> str:
        if values == ("email",):
            raise PlaywrightError("Unexpected token in selector")
        return real(tag, how, values)

    monkeypatch.setattr(_dom, "attribute_selector", refusing)
    with driving() as (driver, _, _, _):
        form = _read(driver)

    refs = {c.label: c.reference for c in form.controls}
    assert form.status is DriverStatus.OK
    assert refs["Email"] == encode("input", "nth", "1")


def test_a_capped_list_says_it_was_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_dom, "MAX_CONTROLS", 3)
    with driving() as (driver, _, _, _):
        form = _read(driver)

    assert len(form.controls) == 3 and form.controls_truncated
    assert len(form.submit_controls) == 3 and form.submit_controls_truncated


def test_a_form_inside_a_frame_is_reported_not_ok() -> None:
    with driving() as (driver, _, _, _):
        form = _read(driver, f"{BASE}/framed.html")

    assert form.status is DriverStatus.FORM_IN_FRAME
    assert form.controls == ()


def test_a_page_without_a_form_waits_briefly_then_says_so() -> None:
    with driving() as (driver, _, pages, _):
        form = _read(driver, f"{BASE}/empty.html")

    assert form.status is DriverStatus.NO_FORM
    # The wall check's wait for a control or a wall, then the read's wait for a control.
    assert pages.made[0].waits == [
        ("attached", _walls.RENDER_WAIT_MS),
        ("attached", _dom.RENDER_WAIT_MS),
    ]


def test_a_redirect_to_another_host_is_refused() -> None:
    pages = Pages({"http://localhost:8765/application.html": "<form></form>"})
    pages.prepare.append(
        lambda page: page.redirects.update({APPLICATION: "http://localhost:8765/application.html"})
    )
    with driving(pages) as (driver, _, made, _):
        form = _read(driver)
        result = driver.fill_form(FillPlan(url=APPLICATION))

    assert (form.status, result.status) == (DriverStatus.HOST_REFUSED, DriverStatus.HOST_REFUSED)
    assert all(page.calls == [] for page in made.made)


def test_a_refused_host_launches_nothing() -> None:
    launcher = FakeLauncher(Pages())
    driver = FormDriver(REFUSE_ALL, launcher=launcher, floor=no_floor)

    form = driver.read_form(FormRequest(url=APPLICATION))
    result = driver.fill_form(FillPlan(url=APPLICATION, entries=()))

    assert (form.status, result.status) == (DriverStatus.HOST_REFUSED, DriverStatus.HOST_REFUSED)
    assert launcher.threads == []


@pytest.mark.parametrize(
    "url",
    [
        APPLICATION,  # plain http on loopback: the floor refuses it, whatever the policy says
        "https://127.0.0.1/apply",
        "https://localhost/apply",
        "https://host.docker.internal/apply",
        "https://intranet/apply",
        "https://10.0.0.8/apply",
        "https://[::1]/apply",
    ],
)
def test_the_production_floor_refuses_before_any_policy(url: str) -> None:
    asked: list[tuple[str, str, int | None]] = []

    def admit_everything(scheme: str, host: str, port: int | None) -> bool:
        asked.append((scheme, host, port))
        return True

    launcher = FakeLauncher(Pages())
    form = FormDriver(admit_everything, launcher=launcher).read_form(FormRequest(url=url))

    assert form.status is DriverStatus.HOST_REFUSED
    assert asked == [] and launcher.threads == []


def test_the_policy_receives_scheme_host_and_port() -> None:
    asked: list[tuple[str, str, int | None]] = []

    def record(scheme: str, host: str, port: int | None) -> bool:
        asked.append((scheme, host, port))
        return False

    FormDriver(record, launcher=FakeLauncher(Pages())).read_form(
        FormRequest(url="https://Boards.Greenhouse.io:8443/acme/jobs/1")
    )

    assert asked == [("https", "boards.greenhouse.io", 8443)]


def test_a_policy_that_raises_refuses() -> None:
    def broken(scheme: str, host: str, port: int | None) -> bool:
        raise RuntimeError(host)

    launcher = FakeLauncher(Pages())
    driver = FormDriver(broken, launcher=launcher, floor=no_floor)
    form = driver.read_form(FormRequest(url=APPLICATION))

    assert form.status is DriverStatus.HOST_REFUSED
    assert launcher.threads == []


def test_a_launch_failure_is_driver_unavailable_with_the_remedy() -> None:
    error = PlaywrightError("Chromium distribution 'msedge' is not found")
    with driving(fail=error) as (driver, _, _, _):
        form = _read(driver)
        result = driver.fill_form(FillPlan(url=APPLICATION))

    assert form.status is DriverStatus.DRIVER_UNAVAILABLE
    assert form.remedy == BROWSER_REMEDY
    assert result.status is DriverStatus.DRIVER_UNAVAILABLE
    assert result.remedy == BROWSER_REMEDY


@pytest.mark.parametrize(
    ("options", "status"),
    [
        ({"fail_goto": True}, DriverStatus.NAVIGATION_FAILED),
        ({"status_ok": False}, DriverStatus.NAVIGATION_FAILED),
    ],
)
def test_a_failed_load_is_navigation_failed(options: dict[str, bool], status: DriverStatus) -> None:
    with driving(Pages(**options)) as (driver, launcher, _, _):
        form = _read(driver)
        result = driver.fill_form(FillPlan(url=APPLICATION))

    assert (form.status, result.status) == (status, status)
    assert all(browser.closed.is_set() for browser in launcher.browsers)


def test_a_window_closed_during_the_load_is_window_closed() -> None:
    pages = Pages()
    pages.prepare.append(lambda page: setattr(page, "close_on_goto", True))
    with driving(pages) as (driver, _, _, _):
        form = _read(driver)

    assert form.status is DriverStatus.WINDOW_CLOSED


def test_a_failure_while_reading_is_failed_and_carries_no_detail() -> None:
    pages = Pages()
    pages.prepare.append(lambda page: setattr(page, "raise_on_text", True))
    with driving(pages) as (driver, _, _, _):
        form = _read(driver)
        result = driver.fill_form(FillPlan(url=APPLICATION))

    assert form == ObservedForm(host="127.0.0.1", status=DriverStatus.FAILED)
    assert result.status is DriverStatus.FAILED


def test_a_context_that_cannot_open_a_page_is_failed() -> None:
    with driving(fail_new_page=True) as (driver, _, _, _):
        form = _read(driver)

    assert form.status is DriverStatus.FAILED


def test_a_browser_that_fails_to_close_keeps_the_result_and_frees_the_slot() -> None:
    with driving(fail_close=True) as (driver, _, _, _):
        form = _read(driver)
        again = _read(driver)

    assert (form.status, again.status) == (DriverStatus.OK, DriverStatus.OK)


def test_a_worker_that_cannot_start_frees_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with driving() as (driver, _, _, _):
        monkeypatch.setattr(threading.Thread, "start", refuse)
        form = driver.read_form(FormRequest(url=APPLICATION))
        monkeypatch.undo()
        again = _read(driver)

    assert (form.status, again.status) == (DriverStatus.FAILED, DriverStatus.OK)


# --------------------------------------------------------------------------- the deadline


class SteppingClock:
    """A monotonic clock that jumps ``step`` seconds each time it is read."""

    def __init__(self, step: float) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def test_a_read_past_its_deadline_ends_deadline() -> None:
    pages = Pages()
    launcher = FakeLauncher(pages)
    driver = FormDriver(
        admit_loopback,
        launcher=launcher,
        floor=no_floor,
        clock=SteppingClock(1.0),
        deadline_seconds=5.0,
    )

    form = driver.read_form(FormRequest(url=APPLICATION))
    _join(driver)

    assert form.status is DriverStatus.DEADLINE


def test_a_fill_past_its_deadline_returns_what_it_set() -> None:
    with driving() as (driver, _, _, _):
        form = _read(driver)
        clock = SteppingClock(0.0)
        driver._clock = clock
        driver._deadline_seconds = 100.0
        pages_seen: list[FakePage] = []

        def advance() -> None:
            clock.now += 1_000.0  # the first settle uses up the whole budget

        driver._launcher = FakeLauncher(_with(pages_seen, on_settle=advance))
        result = driver.fill_form(
            FillPlan(
                url=APPLICATION,
                entries=_entries(form, {"First name": "Ada", "Phone": "1", "Email": "a@b.c"}),
            )
        )

    assert result.status is DriverStatus.DEADLINE
    assert [c.label for c in result.filled] == ["First name"]


def test_the_caller_stops_waiting_at_the_deadline_and_the_window_is_not_handed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_driver, "DEADLINE_GRACE_SECONDS", 0.0)
    release = threading.Event()
    pages = Pages()

    def stuck() -> FakePage:
        release.wait(5)
        return pages()

    launcher = FakeLauncher(stuck)
    driver = FormDriver(admit_loopback, launcher=launcher, floor=no_floor, deadline_seconds=0.05)

    result = driver.fill_form(FillPlan(url=SINGLE))
    release.set()
    _join(driver)

    assert result.status is DriverStatus.DEADLINE
    assert launcher.browsers[0].closed.is_set()  # abandoned: closed, never handed over


def _with(seen: list[FakePage], **hooks: Any) -> Any:  # noqa: ANN401
    """A page factory whose pages carry ``hooks`` (``on_call``, ``on_settle``)."""
    pages = Pages()

    def make() -> FakePage:
        page = pages()
        for name, hook in hooks.items():
            setattr(page, name, hook)
        seen.append(page)
        return page

    return make


# --------------------------------------------------------------------------- fill_form


def _plan(form: ObservedForm, tmp_path: Path) -> FillPlan:
    resume = tmp_path / "Ada - CV.pdf"
    resume.write_bytes(b"%PDF-1.4 fixture")
    values = {
        "First name": "TYPED-VALUE-first-7f3a",
        "Email": "typed-value@example.invalid",
        "Phone": "+33 1 00 00 00 00\r\nline two",
        "Why do you want to join us?": "TYPED-VALUE-answer-7f3a",
        "Country": "FR",
        "Resume": str(resume),
        "Contract: Permanent": "true",
        "I agree to the privacy notice": "true",
        "Contract: Interim": "true",
        "remote_chip": "true",
        "Location": "Paris",
        "Create a password": "TYPED-VALUE-secret-7f3a",  # pragma: allowlist secret
    }
    return FillPlan(url=APPLICATION, entries=_entries(form, values))


def test_fill_sets_native_controls_declines_the_rest_and_lists_submits_untouched(
    tmp_path: Path,
) -> None:
    with driving(upload_root=tmp_path) as (driver, _, pages, _):
        form = _read(driver)
        result = driver.fill_form(_plan(form, tmp_path))
        page = pages.made[-1]

        assert result.status is DriverStatus.OK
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
        [upload] = [c for c in result.filled if c.kind is FilledKind.FILE]
        assert upload.file_name == "Ada - CV.pdf"
        assert [(s.kind, s.label) for s in result.submit_controls] == EXPECTED_SUBMITS
        assert result.page_actions == () and result.notice is None
        assert "TYPED-VALUE" not in result.model_dump_json()
        methods = {(call.method, call.target) for call in page.calls}
        assert methods == {
            ("fill", "input:first_name"),
            ("fill", "input:email"),
            ("fill", "input:phone"),
            ("fill", "textarea:why"),
            ("select_option", "select:country"),
            ("set_input_files", "input:resume"),
            ("set_checked", "input:contract"),
            ("set_checked", "input:consent"),
        }
        assert all(call.kwargs.get("timeout") for call in page.calls)
        settles = [timeout for timeout in page.settles if timeout == _driver.SETTLE_MS]
        assert len(settles) == len(_plan(form, tmp_path).entries)  # a settle after each


def test_submit_controls_are_enumerated_before_the_first_value_is_set(tmp_path: Path) -> None:
    with driving(upload_root=tmp_path) as (driver, _, pages, _):
        form = _read(driver)
        driver.fill_form(_plan(form, tmp_path))
        log = pages.made[-1].log

    first_set = next(index for index, event in enumerate(log) if event[0] == "call")
    for selector in ("button", "input", _dom.NAMED_SELECTOR, "form"):
        assert log.index(("locator", selector)) < first_set


def test_fill_hands_the_window_over_and_holds_the_slot_until_closed_by_hand(
    tmp_path: Path,
) -> None:
    with driving(upload_root=tmp_path) as (driver, launcher, pages, _):
        form = _read(driver)
        result = driver.fill_form(_plan(form, tmp_path))
        browser = launcher.browsers[-1]

        assert result.status is DriverStatus.OK
        assert not browser.closed.is_set()  # handed over: still open
        assert driver.read_form(FormRequest(url=APPLICATION)).status is DriverStatus.DRIVER_BUSY
        assert driver.fill_form(FillPlan(url=APPLICATION)).status is DriverStatus.DRIVER_BUSY
        assert len(launcher.browsers) == 2  # the busy calls launched nothing

        pages.made[-1].close_by_hand()
        assert browser.closed.wait(5)
        _join(driver)
        assert _read(driver).status is DriverStatus.OK


def test_a_disconnected_browser_releases_the_slot() -> None:
    with driving() as (driver, launcher, _, _):
        driver.fill_form(FillPlan(url=SINGLE))
        launcher.browsers[-1].connected = False
        assert launcher.browsers[-1].closed.wait(5)
        _join(driver)
        assert _read(driver).status is DriverStatus.OK


def test_the_companion_stop_closes_a_handed_over_window_says_so_and_waits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with driving() as (driver, launcher, _, stop):
        driver.fill_form(FillPlan(url=SINGLE))
        assert not launcher.browsers[-1].closed.is_set()
        stop.close(timeout=5)

        assert launcher.browsers[-1].closed.is_set()  # close() returned after the join
        assert driver._worker is not None and not driver._worker.is_alive()

    assert HANDED_OVER_CLOSING in capsys.readouterr().err


def test_a_second_operation_while_one_runs_is_busy_at_once() -> None:
    started, release = threading.Event(), threading.Event()
    pages = Pages()

    def slow() -> FakePage:
        started.set()
        release.wait(5)
        return pages()

    launcher = FakeLauncher(slow)
    driver = FormDriver(admit_loopback, launcher=launcher, floor=no_floor)
    results: list[ObservedForm] = []
    first = threading.Thread(target=lambda: results.append(_read(driver)))
    first.start()
    assert started.wait(5)

    busy = driver.read_form(FormRequest(url=APPLICATION))
    release.set()
    first.join(5)

    assert busy.status is DriverStatus.DRIVER_BUSY
    assert results[0].status is DriverStatus.OK
    assert len(launcher.threads) == 1


def _close_on(method_count: int) -> Any:  # noqa: ANN401
    """An ``on_call`` hook factory: the window closes on the n-th set."""
    seen: list[FakePage] = []
    calls = {"n": 0}

    def make_hook(page: FakePage) -> Any:  # noqa: ANN401
        def hook(method: str, element: El) -> None:
            calls["n"] += 1
            if calls["n"] == method_count:
                page.close_by_hand()

        return hook

    pages = Pages()

    def make() -> FakePage:
        page = pages()
        page.on_call = make_hook(page)
        seen.append(page)
        return page

    return make


def test_a_window_closed_while_filling_ends_window_closed_with_what_was_set(
    tmp_path: Path,
) -> None:
    with driving(upload_root=tmp_path) as (driver, _, _, _):
        form = _read(driver)
        driver._launcher = FakeLauncher(_close_on(1))
        result = driver.fill_form(_plan(form, tmp_path))

    assert result.status is DriverStatus.WINDOW_CLOSED
    assert [control.label for control in result.filled] == ["First name"]


def test_a_window_closed_during_the_last_entrys_set_is_window_closed_not_fill_failed() -> None:
    with driving() as (driver, _, _, _):
        form = _read(driver)
        entries = _entries(form, {"First name": "Ada", "Phone": "1"})
        driver._launcher = FakeLauncher(_close_on(2))
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=entries))

    assert result.status is DriverStatus.WINDOW_CLOSED
    assert result.declined == ()


def test_a_closed_target_error_is_window_closed_even_before_the_page_says_so() -> None:
    def hook(method: str, element: El) -> None:
        raise PlaywrightError("Target page, context or browser has been closed")

    with driving() as (driver, _, _, _):
        form = _read(driver)
        driver._launcher = FakeLauncher(_with([], on_call=hook))
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"First name": "Ada"}))
        )

    assert result.status is DriverStatus.WINDOW_CLOSED


# --------------------------------------------------------------------------- page_acted


@pytest.mark.parametrize(
    ("event", "payload", "action"),
    [
        ("request", FakeRequest("POST", "http://127.0.0.1:8765/submitted?x=1"), "request"),
        ("popup", None, "popup"),
        ("framenavigated", None, "navigation"),
    ],
)
def test_a_page_that_acts_after_a_set_stops_the_fill_with_a_plain_notice(
    event: str,
    payload: FakeRequest | None,
    action: str,
) -> None:
    seen: list[FakePage] = []

    def act() -> None:
        page = seen[-1]
        if event == "popup":
            popup = FakePage({})
            popup.url = f"{BASE}/win?id=9"  # an admitted host: the page acted, nothing refused
            page.emit("popup", popup)
        elif event == "framenavigated":
            page.url = f"{BASE}/submitted?x=1"
            page.emit("framenavigated", page.main_frame)
        else:
            page.emit("request", payload)

    with driving() as (driver, _, _, _):
        form = _read(driver)
        driver._launcher = FakeLauncher(_with(seen, on_settle=act))
        result = driver.fill_form(
            FillPlan(
                url=APPLICATION,
                entries=_entries(form, {"First name": "Ada", "Email": "a@example.invalid"}),
            )
        )
        handed_over = not driver._launcher.browsers[-1].closed.is_set()

    assert result.status is DriverStatus.PAGE_ACTED
    assert result.notice == PAGE_ACTED_NOTICE
    assert [c.label for c in result.filled] == ["First name"]  # stopped at once
    [acted] = result.page_actions
    assert acted.kind is PageActionKind(action)
    assert "?" not in acted.host and "submitted" not in acted.host  # never a path or query
    if action == "request":
        assert (acted.method, acted.host) == ("POST", "127.0.0.1")
    assert handed_over  # the user sees the window, with the notice


def test_get_requests_and_frame_navigations_are_not_actions() -> None:
    seen: list[FakePage] = []

    def quiet() -> None:
        page = seen[-1]
        page.emit("request", FakeRequest("GET", f"{BASE}/font.woff"))
        child = type("Child", (), {"parent_frame": object(), "url": f"{BASE}/x"})()
        page.emit("framenavigated", child)

    with driving() as (driver, _, _, _):
        form = _read(driver)
        driver._launcher = FakeLauncher(_with(seen, on_settle=quiet))
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"First name": "Ada"}))
        )

    assert result.status is DriverStatus.OK
    assert result.page_actions == ()


def test_a_page_that_moves_to_another_host_before_a_set_stops_the_fill() -> None:
    seen: list[FakePage] = []

    def move() -> None:
        seen[-1].url = "http://localhost:8765/application.html"

    with driving() as (driver, _, _, _):
        form = _read(driver)
        driver._launcher = FakeLauncher(_with(seen, on_settle=move))
        result = driver.fill_form(
            FillPlan(
                url=APPLICATION,
                entries=_entries(form, {"First name": "Ada", "Email": "a@example.invalid"}),
            )
        )

    assert result.status is DriverStatus.HOST_REFUSED
    assert [c.label for c in result.filled] == ["First name"]


# --------------------------------------------------------------------------- declines


def test_controls_with_inline_handlers_are_declined_and_nothing_is_called() -> None:
    url = f"{BASE}/inline_handlers.html"
    with driving() as (driver, _, pages, _):
        form = _read(driver, url)
        result = driver.fill_form(
            FillPlan(
                url=url,
                entries=(
                    *_entries(form, {"City": "paris", "Newsletter": "true", "Quiet field": "fine"}),
                    # Outside the application form, so the read leaves it out (story 6.4); a
                    # plan that names it anyway is still declined.
                    FillEntry(
                        reference="input|id|linked",
                        label="Linked to a scripted form",
                        kind=ControlKind.TEXT,
                        value="x",
                    ),
                ),
            )
        )
        page = pages.made[-1]

    assert "Linked to a scripted form" not in {c.label for c in form.controls}

    assert {(d.label, d.reason) for d in result.declined} == {
        ("City", DeclineReason.PAGE_SCRIPT_ATTACHED),
        ("Newsletter", DeclineReason.PAGE_SCRIPT_ATTACHED),
        ("Linked to a scripted form", DeclineReason.PAGE_SCRIPT_ATTACHED),
    }
    assert [c.label for c in result.filled] == ["Quiet field"]
    assert [call.target for call in page.calls] == ["input:quiet"]


def test_a_control_in_a_shadow_root_is_declined() -> None:
    url = f"{BASE}/shadow.html"
    with driving() as (driver, _, pages, _):
        form = _read(driver, url)
        result = driver.fill_form(
            FillPlan(url=url, entries=_entries(form, {"Remote": "true", "Plain": "x"}))
        )

    assert [(d.label, d.reason) for d in result.declined] == [
        ("Remote", DeclineReason.IN_SHADOW_ROOT)
    ]
    assert [c.label for c in result.filled] == ["Plain"]
    assert [call.target for call in pages.made[-1].calls] == ["input:plain"]


@pytest.mark.parametrize(
    ("label", "kind"),
    [("Last name", ControlKind.TEXT), ("First name", ControlKind.EMAIL)],
)
def test_a_control_that_is_not_what_the_read_saw_is_declined(label: str, kind: ControlKind) -> None:
    with driving() as (driver, _, pages, _):
        form = _read(driver)
        reference = {c.label: c.reference for c in form.controls}["First name"]
        entry = FillEntry(reference=reference, label=label, kind=kind, value="Ada")
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=(entry,)))

    assert [d.reason for d in result.declined] == [DeclineReason.CONTROL_CHANGED]
    assert pages.made[-1].calls == []


def test_a_text_longer_than_its_maxlength_is_declined() -> None:
    with driving() as (driver, _, pages, _):
        form = _read(driver)
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"First name": "A" * 81}))
        )

    assert [d.reason for d in result.declined] == [DeclineReason.INVALID_VALUE]
    assert pages.made[-1].calls == []


def test_uploads_come_only_from_regular_files_inside_the_upload_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "offers"
    root.mkdir()
    inside = root / "cv.pdf"
    inside.write_bytes(b"%PDF")
    outside = tmp_path / "secret.txt"
    outside.write_text("x", encoding="utf-8")
    big = root / "big.pdf"
    big.write_bytes(b"0" * 64)
    folder = root / "folder"
    folder.mkdir()
    monkeypatch.setattr("companion.driver._fill.MAX_UPLOAD_BYTES", 32)
    candidates = {
        str(outside): DeclineReason.INVALID_VALUE,
        str(root / ".." / "secret.txt"): DeclineReason.INVALID_VALUE,
        "offers/cv.pdf": DeclineReason.INVALID_VALUE,
        str(big): DeclineReason.INVALID_VALUE,
        str(folder): DeclineReason.INVALID_VALUE,
        str(root / "missing.pdf"): DeclineReason.INVALID_VALUE,
    }
    with driving(upload_root=root) as (driver, _, pages, _):
        form = _read(driver)
        for value, reason in candidates.items():
            result = driver.fill_form(
                FillPlan(url=APPLICATION, entries=_entries(form, {"Resume": value}))
            )
            pages.made[-1].close_by_hand()
            _join(driver)
            assert [d.reason for d in result.declined] == [reason], value
        ok = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"Resume": str(inside)}))
        )

    assert [(c.kind, c.file_name) for c in ok.filled] == [(FilledKind.FILE, "cv.pdf")]


def test_an_upload_through_a_symbolic_link_is_declined(tmp_path: Path) -> None:
    root = tmp_path / "offers"
    root.mkdir()
    target = root / "cv.pdf"
    target.write_bytes(b"%PDF")
    link = root / "link.pdf"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this machine does not let an unprivileged user create a symbolic link")
    with driving(upload_root=root) as (driver, _, _, _):
        form = _read(driver)
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"Resume": str(link)}))
        )

    assert [d.reason for d in result.declined] == [DeclineReason.INVALID_VALUE]


def test_without_an_upload_root_every_upload_is_declined(tmp_path: Path) -> None:
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF")
    with driving() as (driver, _, _, _):
        form = _read(driver)
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"Resume": str(resume)}))
        )

    assert [d.reason for d in result.declined] == [DeclineReason.INVALID_VALUE]


@pytest.mark.parametrize(
    ("reference", "value", "reason"),
    [
        ("input|id|nowhere", "x", DeclineReason.MISSING),
        ("not-a-reference", "x", DeclineReason.MISSING),
        (encode("input", "nth", "99"), "x", DeclineReason.MISSING),
        (encode("input", "name", "csrf"), "x", DeclineReason.NOT_FILLABLE),
        (encode("input", "nth", "11"), "x", DeclineReason.ACTION_CONTROL),
        (encode("input", "nth", "12"), "x", DeclineReason.ACTION_CONTROL),
        (encode("input", "nth", "13"), "x", DeclineReason.ACTION_CONTROL),
        (encode("input", "nth", "14"), "x", DeclineReason.ACTION_CONTROL),
        (encode("input", "id", "consent"), "maybe", DeclineReason.INVALID_VALUE),
        (encode("input", "name", "contract", "freelance"), "false", DeclineReason.INVALID_VALUE),
    ],
)
def test_entries_the_driver_cannot_set_are_declined_with_nothing_called(
    reference: str, value: str, reason: DeclineReason
) -> None:
    with driving() as (driver, _, pages, _):
        form = _read(driver)
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=(_entry(form, reference, value),))
        )

    assert [d.reason for d in result.declined] == [reason]
    assert result.filled == ()
    assert pages.made[-1].calls == []


def test_unchecking_a_native_checkbox_is_a_choice() -> None:
    with driving() as (driver, _, pages, _):
        form = _read(driver)
        entry = _entry(form, encode("input", "id", "consent"), "False")
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=(entry,)))

    assert [c.kind for c in result.filled] == [FilledKind.CHOICE]
    assert pages.made[-1].calls == [Call("set_checked", "input:consent", False, {"timeout": 5_000})]


HTML_TRAPS = """<!doctype html><html><body><form action="/submitted">
<input id="role_button" type="text" role="button">
<input id="role_combo" type="text" role="combobox">
<input id="disabled" type="text" disabled>
<input id="invisible" type="text" hidden>
<input id="colour" type="color">
<input id="token" type="text" autocomplete="current-password">
<input id="upper" type="Checkbox">
<input id="role_switch" type="checkbox" role="switch">
<input id="target" type="checkbox" formtarget="_blank">
<textarea id="area_role" role="button"></textarea>
<textarea id="area_custom" role="combobox"></textarea>
<select id="sel_disabled" disabled><option value="a">A</option></select>
<input id="file_disabled" type="file" disabled>
<input id="check_disabled" type="checkbox" disabled>
<span role="link"><input id="in_role_link" type="checkbox"></span>
<input id="dup" type="text"><input id="dup" type="text">
</form></body></html>"""
TRAPS = f"{BASE}/traps.html"


@pytest.mark.parametrize(
    ("reference", "value", "reason"),
    [
        (encode("input", "id", "role_button"), "x", DeclineReason.ACTION_CONTROL),
        (encode("input", "id", "role_combo"), "x", DeclineReason.CUSTOM_WIDGET),
        (encode("input", "id", "disabled"), "x", DeclineReason.NOT_FILLABLE),
        (encode("input", "id", "invisible"), "x", DeclineReason.NOT_FILLABLE),
        (encode("input", "id", "colour"), "#ffffff", DeclineReason.NOT_FILLABLE),
        (encode("input", "id", "token"), "x", DeclineReason.CREDENTIAL),
        (encode("input", "id", "upper"), "true", DeclineReason.NOT_PLAIN_CHOICE),
        (encode("input", "id", "role_switch"), "true", DeclineReason.CUSTOM_WIDGET),
        (encode("input", "id", "target"), "true", DeclineReason.NOT_PLAIN_CHOICE),
        (encode("input", "id", "in_role_link"), "true", DeclineReason.NOT_PLAIN_CHOICE),
        (encode("input", "id", "file_disabled"), "x", DeclineReason.NOT_FILLABLE),
        (encode("input", "id", "check_disabled"), "true", DeclineReason.NOT_FILLABLE),
        (encode("input", "id", "dup"), "x", DeclineReason.MISSING),
        (encode("textarea", "id", "area_role"), "a", DeclineReason.CUSTOM_WIDGET),
        (encode("textarea", "id", "area_custom"), "a", DeclineReason.CUSTOM_WIDGET),
        (encode("select", "id", "sel_disabled"), "a", DeclineReason.NOT_FILLABLE),
    ],
)
def test_every_trap_is_declined_with_nothing_called(
    reference: str, value: str, reason: DeclineReason
) -> None:
    with driving(Pages({TRAPS: HTML_TRAPS})) as (driver, _, pages, _):
        form = _read(driver, TRAPS)
        result = driver.fill_form(FillPlan(url=TRAPS, entries=(_entry(form, reference, value),)))

    assert [d.reason for d in result.declined] == [reason]
    assert pages.made[-1].calls == []


def test_a_set_that_fails_is_declined_fill_failed() -> None:
    def fail(method: str, element: El) -> None:
        raise PlaywrightError("element is not attached")

    with driving() as (driver, _, _, _):
        form = _read(driver)
        driver._launcher = FakeLauncher(_with([], on_call=fail))
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=_entries(form, {"First name": "x"}))
        )

    assert [(d.label, d.reason) for d in result.declined] == [
        ("First name", DeclineReason.FILL_FAILED)
    ]


def test_a_survey_that_fails_fails_the_fill_closed_before_anything_is_set() -> None:
    pages = Pages()
    pages.prepare.append(lambda page: setattr(page, "raise_on_text", True))
    entry = FillEntry(
        reference=encode("input", "name", "phone"), label="Phone", kind=ControlKind.TEL, value="1"
    )
    with driving(pages) as (driver, _, _, _):
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=(entry,)))

    assert result.status is DriverStatus.FAILED
    assert result.filled == ()
    assert pages.made[-1].calls == []


# --------------------------------------------------------------------------- references


def test_references_decode_strictly() -> None:
    assert decode(encode("input", "id", "a|b")) is not None
    assert decode(encode("select", "name", "x", "y")) is not None
    for bad in (
        "input|id",
        "frame|id|x",
        "input|xpath|//a",
        "input|nth|-1",
        "input|nth|99999",
        "input|nth|٣",  # an Arabic-Indic digit: isdigit, but not ASCII
        "custom|id|x",
        "custom|name|x",
        "input|id|a|b",
        "input|name|a|b|c",
        "input|id|",
        "input|id|%0A",
    ):
        assert decode(bad) is None, bad


def test_css_strings_escape_quotes_backslashes_and_control_characters() -> None:
    assert css_string('a"b\\c') == '"a\\"b\\\\c"'
    assert css_string("a\nb\x00") == '"a\\a b\\0 "'


def test_a_non_ascii_maxlength_is_ignored() -> None:
    assert _dom.whole_number("٣٠") is None
    assert _dom.whole_number("80") == 80
    assert _dom.whole_number(None) is None


# --------------------------------------------------------------------------- the launch


class FakeChromium:
    def __init__(self, error: Exception | None = None) -> None:
        self.launches: list[dict[str, Any]] = []
        self.error = error
        self.browser = FakeBrowserHandle()

    def launch(self, **kwargs: Any) -> "FakeBrowserHandle":  # noqa: ANN401
        self.launches.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.browser


class FakeBrowserHandle:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakePlaywright:
    def __init__(self, chromium: FakeChromium) -> None:
        self.chromium = chromium

    def __enter__(self) -> "FakePlaywright":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


LAUNCH = {"headless": False, "chromium_sandbox": True}


def test_the_launch_is_visible_sandboxed_on_the_chosen_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chromium = FakeChromium()
    monkeypatch.setattr(_launch, "sync_playwright", lambda: FakePlaywright(chromium))

    with visible_launcher("msedge")() as browser:
        assert browser is chromium.browser

    assert chromium.launches == [{"channel": "msedge", **LAUNCH}]
    assert chromium.browser.closed


def test_a_missing_channel_is_driver_unavailable_and_nothing_is_downloaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chromium = FakeChromium(PlaywrightError("Chromium distribution 'chrome' is not found"))
    monkeypatch.setattr(_launch, "sync_playwright", lambda: FakePlaywright(chromium))
    driver = FormDriver(admit_loopback, launcher=visible_launcher("chrome"), floor=no_floor)

    form = driver.read_form(FormRequest(url=APPLICATION))

    assert form.status is DriverStatus.DRIVER_UNAVAILABLE
    assert form.remedy == BROWSER_REMEDY
    assert chromium.launches == [{"channel": "chrome", **LAUNCH}]


@pytest.mark.parametrize("channel", ["chromium", "firefox", "", "msedge-beta", "MSEDGE"])
def test_an_unsupported_channel_launches_nothing_and_names_its_own_remedy(
    monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    chromium = FakeChromium()
    monkeypatch.setattr(_launch, "sync_playwright", lambda: FakePlaywright(chromium))
    driver = FormDriver(admit_loopback, launcher=visible_launcher(channel), floor=no_floor)

    form = driver.read_form(FormRequest(url=APPLICATION))

    assert form.status is DriverStatus.DRIVER_UNAVAILABLE
    assert form.remedy == CHANNEL_REMEDY
    assert chromium.launches == []


def test_refuse_all_refuses_every_host() -> None:
    hosts = (("https", "boards.greenhouse.io", None), ("http", "127.0.0.1", 80))
    assert not any(REFUSE_ALL(*origin) for origin in hosts)


def test_an_upload_path_with_a_linked_part_is_declined(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from companion.driver import _fill  # noqa: PLC0415

    root = tmp_path / "offers"
    (root / "linked").mkdir(parents=True)
    target = root / "linked" / "cv.pdf"
    target.write_bytes(b"%PDF")
    linked = root / "linked"
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == linked or real(self))

    assert _fill.upload_path(str(target), root) is None
    monkeypatch.undo()
    assert _fill.upload_path(str(target), root) == target.resolve()
