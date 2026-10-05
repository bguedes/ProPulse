"""Story 6.2 on the fake Playwright seam: job boards refused by name, walls that stop the driver.

The job-board check is the driver's own, asked before the floor and whatever policy it holds, at
the request, at the landing and before every set. The wall check is read-only, runs after every
load and before the first value of a fill, and stops with ``captcha``, ``account_required`` or
``login_required`` in that order of precedence; at a wall nothing is set and the window closes.
"""

import inspect
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from fake_browser import FakeLauncher, FakePage, fixture_pages, parse

from companion.driver import EMPLOYER_ATS, DriverStop, FormDriver, HostPolicy, _driver, _walls
from propulse import observability
from propulse.domain.driver import (
    CLIPBOARD_FALLBACK,
    ControlKind,
    DriverStatus,
    FillEntry,
    FillPlan,
    FormRequest,
    ObservedForm,
    WallMarker,
)
from propulse.pipeline.form_driving import FormDriving
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.forms.server import admit_loopback, no_floor

BASE = "http://127.0.0.1:8765"
APPLICATION = f"{BASE}/application.html"
LINKEDIN = "https://www.linkedin.com/jobs/view/4000000001"
INLINE = f"{BASE}/inline.html"
FIELD = '<label for="n">Full name</label><input id="n" name="n" type="text">'
ANCHOR = "https://www.google.com/recaptcha/api2/anchor?k=fixture&size=normal"
INVISIBLE_ANCHOR = "https://www.google.com/recaptcha/api2/anchor?k=fixture&size=invisible"
BFRAME = "https://www.google.com/recaptcha/enterprise/bframe?k=fixture"


class Pages:
    """Fake pages over the fixture forms plus ``extra`` URLs, kept for the test to inspect."""

    def __init__(self, extra: dict[str, str] | None = None) -> None:
        self.extra = extra or {}
        self.redirects: dict[str, str] = {}
        self.made: list[FakePage] = []
        self.on_settle: Any = None

    def __call__(self) -> FakePage:
        page = FakePage({**fixture_pages(BASE), **self.extra})
        page.redirects.update(self.redirects)
        if self.on_settle is not None:
            page.on_settle = lambda: self.on_settle(page)
        self.made.append(page)
        return page


@contextmanager
def driving(
    pages: Pages | None = None, policy: HostPolicy = admit_loopback
) -> Iterator[tuple[FormDriver, FakeLauncher, Pages]]:
    pages = pages or Pages()
    launcher = FakeLauncher(pages)
    stop = DriverStop()
    driver = FormDriver(policy, launcher=launcher, stop=stop, floor=no_floor, poll_seconds=0.01)
    try:
        yield driver, launcher, pages
    finally:
        stop.close(timeout=5)
        _join(driver)


def _join(driver: FormDriver) -> None:
    worker = driver._worker
    if worker is not None:
        worker.join(timeout=5)
        assert not worker.is_alive()


def _read(driver: FormDriver, url: str) -> ObservedForm:
    form = driver.read_form(FormRequest(url=url))
    _join(driver)
    return form


def _inline(body: str, title: str = "Fixture") -> Pages:
    return Pages({INLINE: f"<html><head><title>{title}</title></head><body>{body}</body></html>"})


def _entry(label: str, reference: str) -> FillEntry:
    return FillEntry(reference=reference, label=label, kind=ControlKind.TEXT, value="x")


# --------------------------------------------------------------------------- the fixtures


@pytest.mark.parametrize(
    ("page", "status", "markers"),
    [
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
    ],
)
def test_a_read_stops_at_each_wall_with_no_controls_and_closes_the_window(
    page: str, status: DriverStatus, markers: tuple[WallMarker, ...]
) -> None:
    with driving() as (driver, launcher, pages):
        form = _read(driver, f"{BASE}/{page}")
        [browser] = launcher.browsers
        assert browser.closed.is_set()

    assert (form.status, form.wall_markers) == (status, markers)
    assert form.controls == () and form.submit_controls == ()
    assert form.refused_as is None
    assert pages.made[0].calls == []
    assert form.status in CLIPBOARD_FALLBACK


@pytest.mark.parametrize(
    "page", ["login.html", "signup.html", "workday_account.html", "captcha_widget.html"]
)
def test_a_fill_at_a_wall_sets_nothing_and_closes_the_window_without_a_hand_over(
    page: str,
) -> None:
    url = f"{BASE}/{page}"
    plan = FillPlan(
        url=url,
        entries=(
            _entry("Email", "input|nth|0"),
            _entry("Password", "input|nth|1"),  # pragma: allowlist secret
            _entry("Full name", "input|id|full_name"),
        ),
    )
    with driving() as (driver, launcher, pages):
        result = driver.fill_form(plan)
        _join(driver)  # no stop was asked: the window closed by itself, never handed over
        assert launcher.browsers[0].closed.is_set()

    assert result.status in {
        DriverStatus.LOGIN_REQUIRED,
        DriverStatus.ACCOUNT_REQUIRED,
        DriverStatus.CAPTCHA,
    }
    assert result.wall_markers
    assert result.filled == () and result.declined == ()
    assert pages.made[0].calls == []


@pytest.mark.parametrize("page", ["captcha_invisible.html", "badge_application.html"])
def test_an_invisible_captcha_is_no_stop_and_is_recorded_on_the_result(page: str) -> None:
    url = f"{BASE}/{page}"
    with driving() as (driver, _, _):
        form = _read(driver, url)
        result = driver.fill_form(
            FillPlan(
                url=url,
                entries=(
                    FillEntry(
                        reference=form.controls[0].reference,
                        label=form.controls[0].label,
                        kind=form.controls[0].kind,
                        value="Ada",
                    ),
                ),
            )
        )

    assert (form.status, form.wall_markers) == (DriverStatus.OK, (WallMarker.CAPTCHA_ON_SUBMIT,))
    assert form.controls
    assert (result.status, result.wall_markers) == (
        DriverStatus.OK,
        (WallMarker.CAPTCHA_ON_SUBMIT,),
    )
    assert [c.label for c in result.filled] == [form.controls[0].label]


def test_a_redirect_to_a_login_path_is_a_login_wall() -> None:
    pages = Pages({f"{BASE}/careers/login": (fixture_pages(BASE)[f"{BASE}/login_path.html"])})
    pages.redirects[f"{BASE}/apply-then-login"] = f"{BASE}/careers/login"
    with driving(pages) as (driver, _, _):
        form = _read(driver, f"{BASE}/apply-then-login")
        plain = _read(driver, f"{BASE}/login_path.html")

    assert (form.status, form.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.LOGIN_PATH,),
    )
    assert plain.status is DriverStatus.OK  # the same page off a login path is no wall


# --------------------------------------------------------------------------- each marker


@pytest.mark.parametrize(
    ("body", "status", "markers"),
    [
        (
            f'{FIELD}<iframe src="{ANCHOR}"></iframe>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            f'{FIELD}<div hidden><iframe src="{BFRAME}"></iframe></div>',
            DriverStatus.OK,
            (),
        ),
        (
            f'{FIELD}<iframe src="{BFRAME}"></iframe>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            f'{FIELD}<iframe src="{INVISIBLE_ANCHOR}"></iframe>',
            DriverStatus.OK,
            (WallMarker.CAPTCHA_ON_SUBMIT,),
        ),
        (
            f'{FIELD}<iframe src="https://newassets.hcaptcha.com/captcha/v1/x/static/'
            'hcaptcha.html#frame=checkbox&id=1"></iframe>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            f'{FIELD}<iframe src="https://newassets.hcaptcha.com/captcha/v1/x/static/'
            'hcaptcha.html#frame=checkbox&size=invisible"></iframe>',
            DriverStatus.OK,
            (WallMarker.CAPTCHA_ON_SUBMIT,),
        ),
        (
            f'{FIELD}<iframe src="https://challenges.cloudflare.com/cdn-cgi/x"></iframe>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            f'{FIELD}<iframe src="https://client-api.arkoselabs.com/fc/x"></iframe>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            f'{FIELD}<iframe src="https://geo.captcha-delivery.com/captcha/?x=1"></iframe>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            f'{FIELD}<div class="h-captcha"></div>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_WIDGET,),
        ),
        (
            f'{FIELD}<div class="cf-turnstile"></div>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_WIDGET,),
        ),
        (
            f'{FIELD}<div data-sitekey="k"></div>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_WIDGET,),
        ),
        (
            f'{FIELD}<div hidden><div class="g-recaptcha" data-sitekey="k"></div></div>',
            DriverStatus.OK,
            (),
        ),
        (
            f'{FIELD}<div class="h-captcha" data-size="invisible"></div>',
            DriverStatus.OK,
            (WallMarker.CAPTCHA_ON_SUBMIT,),
        ),
        (
            f'{FIELD}<form action="/x?__cf_chl_tk=1"></form>',
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_INTERSTITIAL,),
        ),
        (
            f'{FIELD}<script src="/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1">'
            "</script>",
            DriverStatus.CAPTCHA,
            (WallMarker.CHALLENGE_INTERSTITIAL,),
        ),
        (
            f'{FIELD}<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>',
            DriverStatus.OK,
            (),
        ),
        (
            f"{FIELD}<button>Create an account</button>",
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.ACCOUNT_WORDS,),
        ),
        (
            f"{FIELD}<h2>Créer mon compte</h2>",
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.ACCOUNT_WORDS,),
        ),
        (
            f'{FIELD}<a href="/x">S’inscrire</a>',
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.ACCOUNT_WORDS,),
        ),
        (
            f'{FIELD}<input type="submit" value="Sign up">',
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.ACCOUNT_WORDS,),
        ),
        (
            f'{FIELD}<div role="heading">Inscription</div>',
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.ACCOUNT_WORDS,),
        ),
        (
            f"{FIELD}<div hidden><button>Register</button></div>",
            DriverStatus.OK,
            (),
        ),
        (
            f"{FIELD}<h2>{'Why we ask candidates to register their interest early ' * 2}</h2>",
            DriverStatus.OK,
            (),
        ),
        (f"{FIELD}<p>Sign up for our newsletter</p>", DriverStatus.OK, ()),
        (
            f'{FIELD}<button data-automation-id="createAccountSubmitButton">Go</button>',
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.ACCOUNT_CONTROL,),
        ),
        (
            f'{FIELD}<button data-automation-id="signInSubmitButton">Go</button>',
            DriverStatus.LOGIN_REQUIRED,
            (WallMarker.SIGN_IN_CONTROL,),
        ),
        (
            f'{FIELD}<input type="password" autocomplete="section-a new-password">',
            DriverStatus.ACCOUNT_REQUIRED,
            (WallMarker.NEW_PASSWORD_FIELD,),
        ),
        (
            f'{FIELD}<div hidden><input type="password"></div>',
            DriverStatus.OK,
            (),
        ),
    ],
)
def test_each_marker_is_seen_and_named(
    body: str, status: DriverStatus, markers: tuple[WallMarker, ...]
) -> None:
    with driving(_inline(body)) as (driver, _, pages):
        form = _read(driver, INLINE)

    assert (form.status, form.wall_markers) == (status, markers)
    assert pages.made[0].calls == []


def test_a_cloudflare_title_alone_is_an_interstitial() -> None:
    with driving(_inline(FIELD, title="Just a moment...")) as (driver, _, _):
        form = _read(driver, INLINE)

    assert (form.status, form.wall_markers) == (
        DriverStatus.CAPTCHA,
        (WallMarker.CHALLENGE_INTERSTITIAL,),
    )


@pytest.mark.parametrize(
    ("body", "status", "markers"),
    [
        (
            '<div class="g-recaptcha" data-sitekey="k"></div><input type="password">'
            '<input type="password"><a data-automation-id="signInLink" href="/x">in</a>',
            DriverStatus.CAPTCHA,
            (
                WallMarker.CHALLENGE_WIDGET,
                WallMarker.NEW_PASSWORD_FIELD,
                WallMarker.SIGN_IN_CONTROL,
            ),
        ),
        (
            # One sign-in password with a "Create an account" link is a login step.
            '<form><input type="password"><a href="/x">Create an account</a></form>',
            DriverStatus.LOGIN_REQUIRED,
            (WallMarker.PASSWORD_FIELD, WallMarker.ACCOUNT_WORDS),
        ),
        (
            '<input type="password"><a data-automation-id="signInLink" href="/x">in</a>',
            DriverStatus.LOGIN_REQUIRED,
            (WallMarker.PASSWORD_FIELD, WallMarker.SIGN_IN_CONTROL),
        ),
    ],
)
def test_the_precedence_is_captcha_then_account_then_login(
    body: str, status: DriverStatus, markers: tuple[WallMarker, ...]
) -> None:
    with driving(_inline(body)) as (driver, _, _):
        form = _read(driver, INLINE)

    assert (form.status, form.wall_markers) == (status, markers)


def test_a_wall_that_appears_before_the_first_set_stops_the_fill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    survey = _driver.survey_submit_controls
    login = fixture_pages(BASE)[f"{BASE}/login.html"]

    def survey_then_turn_into_a_login(page: FakePage, budget: Any) -> Any:  # noqa: ANN401
        found = survey(page, budget)
        page.root = parse(login)  # the page renders its sign-in step after the load
        return found

    monkeypatch.setattr(_driver, "survey_submit_controls", survey_then_turn_into_a_login)
    with driving() as (driver, _, pages):
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=(_entry("First name", "input|id|first_name"),))
        )

    assert (result.status, result.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.PASSWORD_FIELD, WallMarker.IDENTIFIER_FIRST),
    )
    assert result.filled == ()
    assert result.submit_controls  # enumerated before the wall was seen, all untouched
    assert pages.made[0].calls == []


def test_the_wall_check_only_reads() -> None:
    with driving(_inline(f"{FIELD}<button>Register</button>")) as (driver, _, pages):
        form = _read(driver, INLINE)
        seen = [selector for kind, selector in pages.made[0].log if kind == "locator"]

    assert form.status is DriverStatus.ACCOUNT_REQUIRED
    assert _walls.PASSWORDS in seen and _walls.FORMS in seen
    assert pages.made[0].calls == []


def test_a_wall_check_past_the_deadline_ends_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    def late(page: Any, budget: Any, **options: Any) -> Any:  # noqa: ANN401
        raise _driver.DeadlineError

    monkeypatch.setattr(_driver, "survey_walls", late)
    with driving() as (driver, _, _):
        form = _read(driver, APPLICATION)

    assert form.status is DriverStatus.DEADLINE


# --------------------------------------------------------------------------- job boards


def _admit_everything(scheme: str, host: str, port: int | None) -> bool:
    return True


@pytest.mark.parametrize(
    ("url", "board"),
    [
        (LINKEDIN, "linkedin.com"),
        ("https://lnkd.in/abc", "lnkd.in"),
        ("https://fr.indeed.com/viewjob?jk=1", "indeed.com"),
        ("https://www.indeed.com.au/job/1", "indeed.com.au"),
        ("https://www.stepstone.de/job/1", "stepstone.de"),
        ("http://www.linkedin.com:8080/jobs/view/1", "linkedin.com"),
    ],
)
def test_a_requested_job_board_is_refused_by_name_before_any_launch(url: str, board: str) -> None:
    launcher = FakeLauncher(Pages())
    # Even a policy that admits everything, and no floor at all, cannot reach a job board.
    driver = FormDriver(_admit_everything, launcher=launcher, floor=no_floor)

    form = driver.read_form(FormRequest(url=url))
    result = driver.fill_form(FillPlan(url=url))

    assert (form.status, form.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, board)
    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, board)
    assert launcher.threads == []


def test_a_landing_on_a_job_board_is_refused_by_name() -> None:
    pages = Pages({LINKEDIN: "<form><input name='q'></form>"})
    pages.redirects[APPLICATION] = LINKEDIN
    with driving(pages, _admit_everything) as (driver, _, made):
        form = _read(driver, APPLICATION)
        result = driver.fill_form(
            FillPlan(url=APPLICATION, entries=(_entry("First name", "input|id|first_name"),))
        )

    assert (form.status, form.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert all(page.calls == [] for page in made.made)


def test_a_page_that_moves_to_a_job_board_before_a_set_stops_the_fill() -> None:
    pages = Pages()
    pages.on_settle = lambda page: setattr(page, "url", "https://uk.indeed.com/jobs")
    with driving(pages) as (driver, _, _):
        result = driver.fill_form(
            FillPlan(
                url=APPLICATION,
                entries=(
                    _entry("First name", "input|id|first_name"),
                    FillEntry(
                        reference="input|id|email",
                        label="Email",
                        kind=ControlKind.EMAIL,
                        value="a@example.invalid",
                    ),
                ),
            )
        )

    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "indeed.com")
    assert [c.label for c in result.filled] == ["First name"]


def test_a_landing_on_a_sign_in_provider_is_a_login_wall() -> None:
    google = "https://accounts.google.com/v3/signin/identifier"
    pages = Pages({google: "<form><input type='email' name='identifier'></form>"})
    pages.redirects[APPLICATION] = google
    with driving(pages) as (driver, _, made):
        form = _read(driver, APPLICATION)

    assert (form.status, form.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.IDENTITY_PROVIDER,),
    )
    assert made.made[0].calls == []


def test_a_requested_sign_in_provider_is_simply_refused() -> None:
    launcher = FakeLauncher(Pages())
    driver = FormDriver(EMPLOYER_ATS, launcher=launcher)

    form = driver.read_form(FormRequest(url="https://login.microsoftonline.com/common"))

    assert (form.status, form.wall_markers) == (DriverStatus.HOST_REFUSED, ())
    assert launcher.threads == []


def test_a_page_that_moves_to_a_sign_in_provider_before_a_set_stops_the_fill() -> None:
    pages = Pages()
    pages.on_settle = lambda page: setattr(page, "url", "https://acme.okta.com/login")
    with driving(pages) as (driver, _, _):
        result = driver.fill_form(
            FillPlan(
                url=APPLICATION,
                entries=(
                    _entry("First name", "input|id|first_name"),
                    _entry("Phone", "input|name|phone"),
                ),
            )
        )

    assert (result.status, result.wall_markers) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.IDENTITY_PROVIDER,),
    )
    assert [c.label for c in result.filled] == ["First name"]


# ------------------------------------------------------------- built as start builds it


def test_the_container_passes_the_url_through_and_the_driver_start_builds_refuses_it(
    tmp_path: Path,
) -> None:
    from companion import launcher as companion_launcher  # noqa: PLC0415

    sink = RecordingSink()
    observability.configure(sink)
    fake = FakeLauncher(Pages())
    try:
        policy = inspect.signature(companion_launcher.start).parameters["host_policy"].default
        driver = companion_launcher._form_driver(
            {companion_launcher.BROWSER_CHANNEL_VAR: "chrome"},
            policy,
            lambda channel: fake,
            DriverStop(),
            tmp_path,
        )
        service = FormDriving(driver)  # the pipeline service: no pre-filter, it calls the port
        form = service.read_form(FormRequest(url=LINKEDIN))
        result = service.fill_form(
            FillPlan(url=LINKEDIN, entries=(_entry("First name", "input|id|first_name"),))
        )
        other = service.read_form(FormRequest(url="https://careers.example.com/apply/1"))
    finally:
        observability.configure(None)

    assert (form.status, form.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert (result.status, result.refused_as) == (DriverStatus.JOB_BOARD_REFUSED, "linkedin.com")
    assert other.status is DriverStatus.HOST_REFUSED
    assert fake.threads == []  # zero launches: no window opened for any of them
    assert [(e.status, e.payload["refused_as"]) for e in sink.entries if e.payload] == [
        ("job_board_refused", "linkedin.com"),
        ("job_board_refused", "linkedin.com"),
        ("host_refused", None),
    ]
