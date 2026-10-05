"""Story 6.2 review fixes on the fake seam: the gate before page actions, popups, the job-board
route, walls before every set, and walls that render after the load."""

from typing import Any

import pytest
from fake_browser import FakeLauncher, FakePage, FakePopup, FakeRequest, parse
from playwright.sync_api import Error as PlaywrightError
from test_driver_walls import APPLICATION, BASE, LINKEDIN, Pages, _entry, _join, _read, driving

from companion.driver import _driver, _walls, _watch
from companion.driver._watch import JobBoardBlock, is_job_board_url
from propulse.domain.driver import (
    ControlKind,
    DriverStatus,
    FillEntry,
    FillPlan,
    WallMarker,
)

GOOGLE = "https://accounts.google.com/v3/signin/identifier"
SIGN_IN = '<form><input type="password" name="secret_in"><button>Sign in</button></form>'
TWO_ENTRIES = (
    _entry("First name", "input|id|first_name"),
    FillEntry(
        reference="input|id|email", label="Email", kind=ControlKind.EMAIL, value="a@example.invalid"
    ),
)


def _fill(pages: Pages, entries: tuple[FillEntry, ...] = TWO_ENTRIES) -> tuple[Any, Any]:
    """Fill the application form; the result, and whether the window was left open."""
    with driving(pages) as (driver, launcher, _):
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=entries))
        open_after = not launcher.browsers[-1].closed.is_set()
        _join_if_closed(driver, open_after)
        return result, open_after


def _join_if_closed(driver: Any, open_after: bool) -> None:  # noqa: ANN401
    if not open_after:
        _join(driver)


def _navigate_to(url: str) -> Any:  # noqa: ANN401
    """An ``on_settle`` hook: the page's script sends the main frame to ``url``, once."""
    done: list[bool] = []

    def act(page: FakePage) -> None:
        if done:
            return
        done.append(True)
        page.emit("request", FakeRequest("GET", url, navigation=True, frame=page.main_frame))
        page.url = url
        page.emit("framenavigated", page.main_frame)

    return act


# --------------------------------------------------------------------------- gate first


@pytest.mark.parametrize(
    ("url", "status", "refused_as", "markers"),
    [
        (LINKEDIN, DriverStatus.JOB_BOARD_REFUSED, "linkedin.com", ()),
        (GOOGLE, DriverStatus.LOGIN_REQUIRED, None, (WallMarker.IDENTITY_PROVIDER,)),
        ("https://elsewhere.example/x", DriverStatus.HOST_REFUSED, None, ()),
    ],
)
def test_a_mid_fill_navigation_is_named_before_page_acted_and_never_handed_over(
    url: str, status: DriverStatus, refused_as: str | None, markers: tuple[WallMarker, ...]
) -> None:
    pages = Pages()
    pages.on_settle = _navigate_to(url)

    result, open_after = _fill(pages)

    assert (result.status, result.refused_as, result.wall_markers) == (status, refused_as, markers)
    assert result.notice is None  # named, not page_acted
    assert [c.label for c in result.filled] == ["First name"]
    assert not open_after  # a refused landing is closed, never handed over


def test_a_navigation_blocked_on_its_way_to_a_job_board_is_named() -> None:
    def blocked(page: FakePage) -> None:  # the route aborted it: the URL never changes
        page.emit("request", FakeRequest("GET", LINKEDIN, navigation=True, frame=page.main_frame))

    pages = Pages()
    pages.on_settle = blocked

    result, open_after = _fill(pages)

    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert not open_after


def test_a_child_frame_request_is_not_a_navigation_of_the_page() -> None:
    def framed(page: FakePage) -> None:
        child = type("Child", (), {"parent_frame": page.main_frame})()
        page.emit(
            "request", FakeRequest("GET", "https://x.example/f", navigation=True, frame=child)
        )

    pages = Pages()
    pages.on_settle = framed

    result, _ = _fill(pages)

    assert result.status is DriverStatus.OK


def test_the_last_entrys_navigation_is_gated_too() -> None:
    pages = Pages()
    pages.on_settle = _navigate_to(LINKEDIN)

    result, open_after = _fill(pages, TWO_ENTRIES[:1])

    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert not open_after


def test_a_load_that_fails_on_its_way_to_a_job_board_is_named() -> None:
    pages = Pages()
    pages.redirects[APPLICATION] = LINKEDIN  # not served: the route aborted it
    made: list[FakePage] = []

    def factory() -> FakePage:
        page = pages()
        page.hops[APPLICATION] = [APPLICATION, LINKEDIN]
        made.append(page)
        return page

    with driving(pages) as (driver, _, _):
        driver._launcher = FakeLauncher(factory)
        form = _read(driver, APPLICATION)

    assert (form.status, form.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")


# --------------------------------------------------------------------------- popups


def _open_popup(popup: FakePopup, then: str | None = None) -> Any:  # noqa: ANN401
    done: list[bool] = []

    def act(page: FakePage) -> None:
        if done:
            return
        done.append(True)
        page.emit("popup", popup)
        if then is not None:
            # The context's request event: the popup's first navigation, before it is known.
            page.emit("request", FakeRequest("GET", then, navigation=True, frame=popup.main_frame))

    return act


def test_a_popup_heading_for_a_job_board_is_closed_and_named() -> None:
    popup = FakePopup()
    pages = Pages()
    pages.on_settle = _open_popup(popup, then=LINKEDIN)

    result, open_after = _fill(pages)

    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert popup.closed
    assert not open_after


def test_a_popup_on_a_refused_host_is_closed_and_the_fill_ends_host_refused() -> None:
    popup = FakePopup("https://elsewhere.example/win")
    pages = Pages()
    pages.on_settle = _open_popup(popup)

    result, open_after = _fill(pages)

    assert result.status is DriverStatus.HOST_REFUSED
    assert popup.closed
    assert not open_after


def test_a_popup_on_an_admitted_host_is_page_acted_and_handed_over() -> None:
    popup = FakePopup(f"{BASE}/win")
    pages = Pages()
    pages.on_settle = _open_popup(popup)

    result, open_after = _fill(pages)

    assert result.status is DriverStatus.PAGE_ACTED
    assert not popup.closed
    assert open_after


# --------------------------------------------------------------------------- the route


def test_the_context_aborts_job_boards_for_the_windows_whole_life() -> None:
    with driving() as (driver, launcher, _):
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=TWO_ENTRIES[:1]))
        [(_, context)] = launcher.browsers[0].contexts
        assert result.status is DriverStatus.OK
        [(matcher, handler)] = context.routes  # held, still routed
        assert matcher is is_job_board_url and isinstance(handler, JobBoardBlock)
        assert not context.closed


def test_a_read_routes_job_boards_too() -> None:
    with driving() as (driver, launcher, _):
        _read(driver, APPLICATION)

    [(_, context)] = launcher.browsers[0].contexts
    [(matcher, handler)] = context.routes
    assert matcher is is_job_board_url and isinstance(handler, JobBoardBlock)


# --------------------------------------------------------------------------- walls in time


def test_a_wall_that_appears_mid_fill_stops_before_the_next_set() -> None:
    def sign_in(page: FakePage) -> None:
        page.root = parse(f"<html><body>{SIGN_IN}</body></html>")

    pages = Pages()
    pages.on_settle = sign_in

    result, open_after = _fill(pages)

    assert (result.status, result.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.PASSWORD_FIELD,),
    )
    assert [c.label for c in result.filled] == ["First name"]
    assert not open_after


def test_an_identifier_first_step_that_appears_mid_fill_stops_it() -> None:
    def identifier(page: FakePage) -> None:
        page.root = parse(
            '<html><body><form><input type="email" name="identifier">'
            "<button>Suivant</button></form></body></html>"
        )

    pages = Pages()
    pages.on_settle = identifier

    result, _ = _fill(pages)

    assert (result.status, result.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.IDENTIFIER_FIRST,),
    )


def test_a_read_whose_page_becomes_a_wall_during_the_render_wait_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def render_a_sign_in(page: FakePage) -> None:
        page.root = parse('<html><body><input type="password"></body></html>')

    monkeypatch.setattr(_driver, "wait_for_a_control", render_a_sign_in)
    with driving() as (driver, _, pages):
        form = _read(driver, f"{BASE}/empty.html")

    assert (form.status, form.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.PASSWORD_FIELD,),
    )
    assert form.controls == ()
    assert pages.made[0].calls == []


def test_a_fill_waits_for_the_render_and_stops_at_a_wall_it_shows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def render_a_sign_in(page: FakePage) -> None:
        page.root = parse('<html><body><input type="password"></body></html>')

    monkeypatch.setattr(_driver, "wait_for_content", render_a_sign_in)
    with driving() as (driver, _, pages):
        result = driver.fill_form(FillPlan(url=f"{BASE}/empty.html", entries=TWO_ENTRIES))
        _join(driver)

    assert (result.status, result.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.PASSWORD_FIELD,),
    )
    assert result.filled == ()
    assert pages.made[0].calls == []


def test_the_render_wait_is_bounded_and_quiet_on_a_page_that_never_renders() -> None:
    with driving() as (driver, _, pages):
        form = _read(driver, f"{BASE}/empty.html")

    assert form.status is DriverStatus.NO_FORM
    assert pages.made[0].waits[0][1] == _walls.RENDER_WAIT_MS


def test_a_handed_over_window_keeps_pumping_playwright_events() -> None:
    with driving() as (driver, launcher, _):
        driver.fill_form(FillPlan(url=APPLICATION, entries=TWO_ENTRIES[:1]))
        page = launcher.browsers[0].page
        before = len(page.settles)
        for _ in range(200):
            if len(page.settles) > before + 2:
                break
            launcher.browsers[0].closed.wait(0.01)

    assert len(page.settles) > before  # the hold waits inside Playwright, so routes answer


class _Route:
    """What the context's route hands its handler: the request, and the abort."""

    def __init__(self, request: FakeRequest) -> None:
        self.request = request
        self.aborted = False

    def abort(self, code: str) -> None:
        self.aborted = True


def test_a_popup_navigation_seen_only_by_the_route_is_still_named() -> None:
    # A popup's first navigation can be blocked before the browser reports any request event;
    # the route handler saw it, so the fill names the board and closes the popup.
    popup = FakePopup()
    routes: list[_Route] = []
    contexts: list[Any] = []

    def act(page: FakePage) -> None:
        if routes:
            return
        page.emit("popup", popup)
        blocked = _Route(FakeRequest("GET", LINKEDIN, navigation=True, frame=popup.main_frame))
        routes.append(blocked)
        contexts[0].routes[0][1](blocked)

    pages = Pages()
    pages.on_settle = act
    with driving(pages) as (driver, launcher, _):
        original = launcher._session

        def session() -> Any:  # noqa: ANN401
            manager = original()
            browser = manager.__enter__()
            real_new_context = browser.new_context

            def new_context(**kwargs: Any) -> Any:  # noqa: ANN401
                context = real_new_context(**kwargs)
                contexts.append(context)
                return context

            browser.__dict__["new_context"] = new_context
            return _Entered(manager, browser)

        launcher.__dict__["_session"] = session
        result = driver.fill_form(FillPlan(url=APPLICATION, entries=TWO_ENTRIES))
        _join(driver)

    assert routes[0].aborted
    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert popup.closed


class _Entered:
    """A context manager already entered, handed back as the launcher's session."""

    def __init__(self, manager: Any, browser: Any) -> None:  # noqa: ANN401
        self._manager = manager
        self._browser = browser

    def __enter__(self) -> Any:  # noqa: ANN401
        return self._browser

    def __exit__(self, *exc: object) -> None:
        self._manager.__exit__(*exc)


class _EarlyPopupRequest:
    """A popup's first navigation: Playwright has no frame for it yet, and says so."""

    url = LINKEDIN

    def is_navigation_request(self) -> bool:
        return True

    @property
    def frame(self) -> Any:  # noqa: ANN401
        raise PlaywrightError("Frame for this navigation request is not available")


def test_a_navigation_without_a_frame_yet_is_a_main_frame_navigation() -> None:
    assert _watch._main_navigation(_EarlyPopupRequest())  # type: ignore[arg-type]
