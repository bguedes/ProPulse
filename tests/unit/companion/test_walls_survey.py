"""Story 6.2 review fixes on the fake seam: credentials, identifier-first sign-ins, CAPTCHA
coverage, the account-word scope, login paths, the title, nested frames and re-rendering lists."""

from typing import Any

import pytest
from fake_browser import El, FakeFrame, FakePage, parse
from playwright.sync_api import Error as PlaywrightError
from test_driver_walls import BASE, INLINE, Pages, _inline, _read, driving

from companion.driver import _walls
from companion.driver._dom import Budget
from propulse.domain.ats import AtsType
from propulse.domain.driver import (
    ControlKind,
    DeclineReason,
    DriverStatus,
    FillEntry,
    FillPlan,
    WallMarker,
)

FIELD = '<label for="n">Full name</label><input id="n" name="n" type="text">'
OK: tuple[WallMarker, ...] = ()
NO_DEADLINE = Budget(float("inf"), lambda: 0.0)


def _survey(body: str, title: str = "Fixture") -> tuple[DriverStatus, tuple[WallMarker, ...]]:
    with driving(_inline(body, title=title)) as (driver, _, pages):
        form = _read(driver, INLINE)
    assert pages.made[0].calls == []
    return form.status, form.wall_markers


# --------------------------------------------------------------------------- credentials


@pytest.mark.parametrize(
    ("control", "kind"),
    [
        ('<input id="c" name="c" type="text" autocomplete="section-a username">', ControlKind.TEXT),
        ('<input id="c" name="c" type="text" autocomplete="one-time-code">', ControlKind.TEXT),
        ('<input id="c" name="c" type="text" autocomplete="username webauthn">', ControlKind.TEXT),
        (
            '<input id="c" name="c" type="text" autocomplete="billing current-password">',
            ControlKind.TEXT,
        ),
        ('<input id="c" name="user_password" type="text">', ControlKind.TEXT),
        (
            '<label for="c">Mot de passe</label><input id="c" name="c" type="text">',
            ControlKind.TEXT,
        ),
        # A password at read time, now spelled type=text: still a credential.
        ('<input id="c" name="c" type="text">', ControlKind.PASSWORD),
    ],
)
def test_every_credential_shape_is_declined_and_nothing_is_set(
    control: str, kind: ControlKind
) -> None:
    body = f"<form>{FIELD}<div hidden>{control}</div></form>"
    with driving(_inline(body)) as (driver, _, pages):
        result = driver.fill_form(
            FillPlan(
                url=INLINE,
                entries=(FillEntry(reference="input|id|c", label="Access", kind=kind, value="v"),),
            )
        )

    assert [d.reason for d in result.declined] == [DeclineReason.CREDENTIAL]
    assert pages.made[0].calls == []


@pytest.mark.parametrize(
    "body",
    [
        '<form><input type="email" name="email"><button>Next</button></form>',
        '<form><input type="text" name="username"><button>Continuer</button></form>',
        '<form><input type="text" id="loginId"><div role="button">Suivant</div></form>',
        '<form><input type="email" name="email"><input type="checkbox" name="remember">'
        '<input type="submit" value="Continue"></form>',
        f'<form>{FIELD}<input type="text" name="handle" autocomplete="username"></form>',
    ],
)
def test_an_identifier_first_sign_in_is_a_login_wall(body: str) -> None:
    assert _survey(body) == (DriverStatus.LOGIN_REQUIRED, (WallMarker.IDENTIFIER_FIRST,))


@pytest.mark.parametrize(
    "body",
    [
        f'<form><input type="email" name="email">{FIELD}<button>Next</button></form>',
        '<form><input type="email" name="email"><button>Submit application</button></form>',
        '<form><input type="email" name="email"><textarea></textarea><button>Next</button></form>',
        '<form><input type="text" name="city"><button>Next</button></form>',
    ],
)
def test_an_ordinary_step_is_not_identifier_first(body: str) -> None:
    assert _survey(body) == (DriverStatus.OK, OK)


# --------------------------------------------------------------------------- captcha


@pytest.mark.parametrize(
    "widget",
    [
        '<button class="g-recaptcha" data-sitekey="k" data-callback="go">Apply</button>',
        '<input type="submit" class="h-captcha" data-sitekey="k" value="Apply">',
        '<div class="g-recaptcha" data-sitekey="k" data-callback="go"></div>',
        '<button data-sitekey="k">Apply</button>',
    ],
)
def test_a_submit_bound_site_key_is_captcha_on_submit(widget: str) -> None:
    assert _survey(f"<form>{FIELD}{widget}</form>") == (
        DriverStatus.OK,
        (WallMarker.CAPTCHA_ON_SUBMIT,),
    )


def test_the_submit_bound_fixture_reads_ok_with_captcha_on_submit() -> None:
    with driving() as (driver, _, _):
        form = _read(driver, f"{BASE}/captcha_button.html")

    assert (form.status, form.wall_markers) == (DriverStatus.OK, (WallMarker.CAPTCHA_ON_SUBMIT,))
    assert form.controls


@pytest.mark.parametrize(
    ("body", "markers"),
    [
        ('<div id="px-captcha">Press &amp; Hold</div>', (WallMarker.CHALLENGE_WIDGET,)),
        ("<awswaf-captcha></awswaf-captcha>", (WallMarker.CHALLENGE_WIDGET,)),
        ('<div class="geetest_holder"></div>', (WallMarker.CHALLENGE_WIDGET,)),
        ('<div class="frc-captcha" data-sitekey="k"></div>', (WallMarker.CHALLENGE_WIDGET,)),
        ('<div id="sec-if-cpt-container"></div>', (WallMarker.CHALLENGE_INTERSTITIAL,)),
        (
            '<script src="/_sec/cp_challenge/ak-challenge-4-1.js"></script>',
            (WallMarker.CHALLENGE_INTERSTITIAL,),
        ),
        (
            '<iframe src="https://static.geetest.com/captcha/v4"></iframe>',
            (WallMarker.CHALLENGE_FRAME,),
        ),
        (
            '<iframe src="https://abc123.us-east-1.captcha.awswaf.com/abc/captcha"></iframe>',
            (WallMarker.CHALLENGE_FRAME,),
        ),
    ],
)
def test_more_challenges_are_captcha(body: str, markers: tuple[WallMarker, ...]) -> None:
    assert _survey(f"{FIELD}{body}") == (DriverStatus.CAPTCHA, markers)


def test_hcaptchas_invisible_frame_is_captcha_on_submit() -> None:
    frame = (
        '<iframe src="https://newassets.hcaptcha.com/captcha/v1/x/static/'
        'hcaptcha.html#frame=checkbox-invisible&id=1"></iframe>'
    )
    assert _survey(f"{FIELD}{frame}") == (DriverStatus.OK, (WallMarker.CAPTCHA_ON_SUBMIT,))


def _nested(hidden: bool) -> Pages:
    host_page = f"<html><body><form>{FIELD}</form><iframe src='/embed.html'></iframe></body></html>"
    pages = Pages({INLINE: host_page, f"{BASE}/embed.html": "<p>embed</p>"})
    original = pages.__call__

    def make() -> FakePage:
        page = original()
        real_goto = page.goto

        def goto(url: str, **kwargs: Any) -> Any:  # noqa: ANN401
            response = real_goto(url, **kwargs)
            outer = page.frames_now[0]
            holder = El("iframe", {"hidden": ""} if hidden else {})
            outer.child_frames.append(
                FakeFrame(
                    page,
                    parse(""),
                    "https://www.google.com/recaptcha/api2/bframe?k=x",
                    holder,
                    outer,
                )
            )
            return response

        page.__dict__["goto"] = goto
        return page

    pages.__dict__["__call__"] = make
    return pages


@pytest.mark.parametrize(
    ("hidden", "status"), [(False, DriverStatus.CAPTCHA), (True, DriverStatus.OK)]
)
def test_a_challenge_frame_nested_in_a_child_frame_is_seen_by_its_holders_visibility(
    hidden: bool, status: DriverStatus
) -> None:
    pages = _nested(hidden)
    with driving(Pages()) as (driver, _, _):
        driver._launcher.__dict__["_page_factory"] = pages.__dict__["__call__"]
        form = _read(driver, INLINE)

    assert form.status is status
    assert (WallMarker.CHALLENGE_FRAME in form.wall_markers) is (not hidden)


def test_the_title_is_read_with_page_title_and_an_svg_title_is_ignored() -> None:
    body = f"{FIELD}<svg><title>Just a moment...</title></svg>"
    assert _survey(body, title="Apply") == (DriverStatus.OK, OK)
    assert _survey(FIELD, title="Just a moment...") == (
        DriverStatus.CAPTCHA,
        (WallMarker.CHALLENGE_INTERSTITIAL,),
    )


def test_a_title_that_cannot_be_read_is_no_wall_and_no_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(self: FakePage) -> str:
        raise PlaywrightError("Execution context was destroyed")

    monkeypatch.setattr(FakePage, "title", broken)

    assert _survey(FIELD) == (DriverStatus.OK, OK)


# --------------------------------------------------------------------------- account words


@pytest.mark.parametrize(
    "name",
    [
        "Create your account",
        "Create a new account",
        "Sign-up",
        "Signup",
        "Créez votre compte",
        "Créer votre compte",
        "S'enregistrer",
    ],
)
def test_the_new_account_words_are_an_account_step(name: str) -> None:
    assert _survey(f"<form>{FIELD}<button>{name}</button></form>") == (
        DriverStatus.ACCOUNT_REQUIRED,
        (WallMarker.ACCOUNT_WORDS,),
    )


@pytest.mark.parametrize(
    "name",
    [
        "Sign up for job alerts",
        "Recevoir les alertes emploi : s'inscrire",
        "Sign up for our newsletter",
        "Join our talent community: sign up",
        "Register your interest",
    ],
)
def test_alert_newsletter_and_community_sign_ups_are_no_account_step(name: str) -> None:
    assert _survey(f'<form>{FIELD}<a href="/x">{name}</a></form>') == (DriverStatus.OK, OK)


def test_account_words_outside_the_form_or_in_the_page_chrome_are_ignored() -> None:
    body = (
        '<header><a href="/x">Sign up</a></header><nav><a href="/r">Register</a></nav>'
        f"<form>{FIELD}</form><p><a href='/y'>Create an account</a></p>"
    )
    assert _survey(body) == (DriverStatus.OK, OK)


def test_without_a_form_main_and_dialogs_are_looked_in_and_the_chrome_never() -> None:
    assert _survey("<main><button>Create account</button></main>") == (
        DriverStatus.ACCOUNT_REQUIRED,
        (WallMarker.ACCOUNT_WORDS,),
    )
    assert _survey(f'<form>{FIELD}</form><div role="dialog"><h2>Sign up</h2></div>') == (
        DriverStatus.ACCOUNT_REQUIRED,
        (WallMarker.ACCOUNT_WORDS,),
    )
    assert _survey('<footer><a href="/x">Sign up</a></footer><p>text</p>') == (
        DriverStatus.NO_FORM,
        OK,
    )


def test_an_account_step_past_two_hundred_page_links_is_still_seen() -> None:
    links = "".join(f'<a href="/l{at}">Link {at}</a>' for at in range(250))
    body = f"<div>{links}</div><form>{FIELD}<button>Create account</button></form>"

    assert _survey(body) == (DriverStatus.ACCOUNT_REQUIRED, (WallMarker.ACCOUNT_WORDS,))


def test_a_footer_job_alerts_link_on_an_application_page_reads_ok() -> None:
    with driving() as (driver, _, _):
        form = _read(driver, f"{BASE}/footer_alerts.html")

    assert (form.status, form.wall_markers) == (DriverStatus.OK, OK)


def test_one_sign_in_password_with_account_signs_is_a_login_step() -> None:
    body = (
        '<form><input type="password" name="secret_in">'
        '<a data-automation-id="createAccountLink" href="/x">New here?</a></form>'
    )
    assert _survey(body) == (
        DriverStatus.LOGIN_REQUIRED,
        (WallMarker.PASSWORD_FIELD, WallMarker.ACCOUNT_CONTROL),
    )


# --------------------------------------------------------------------------- login paths


@pytest.mark.parametrize(
    ("path", "family", "expected"),
    [
        ("/careers/login", None, True),
        ("/en-US/Careers/log-in", AtsType.WORKDAY, True),
        ("/users/sign_in", None, True),
        ("/Account/Login.aspx", None, True),
        ("/sso/", None, True),
        ("/auth", AtsType.WORKDAY, True),
        ("/login", AtsType.LEVER, False),  # the company's slug on a Lever board
        ("/sso", AtsType.GREENHOUSE, False),
        ("/auth", AtsType.ASHBY, False),
        ("/login/jobs/123", AtsType.GREENHOUSE, False),
        ("/acme/sso-platform-engineer", AtsType.LEVER, False),
        ("/oauth2/callback", None, False),
        ("", None, False),
    ],
)
def test_a_login_path_is_its_last_segment_never_a_company_slug(
    path: str, family: AtsType | None, expected: bool
) -> None:
    assert _walls._is_login_path(path, family) is expected


class _At:
    """A page stand-in with only a URL, for the location check."""

    def __init__(self, url: str) -> None:
        self.url = url


@pytest.mark.parametrize(
    ("url", "markers"),
    [
        ("https://acme.wd5.myworkdayjobs.com/Careers/#/login", {WallMarker.LOGIN_PATH}),
        ("https://jobs.lever.co/login", set()),
        ("https://jobs.lever.co/acme/1/login", {WallMarker.LOGIN_PATH}),
        ("https://acme.b2clogin.com/x", {WallMarker.IDENTITY_PROVIDER}),
        ("https://acme.ciamlogin.com/x", {WallMarker.IDENTITY_PROVIDER}),
        (
            "https://acme.auth.eu-west-1.amazoncognito.com/login",
            {
                WallMarker.IDENTITY_PROVIDER,
                WallMarker.LOGIN_PATH,
            },
        ),
        ("https://auth.pingone.eu/x", set()),
        ("https://acme.pingone.com/as/authorize", {WallMarker.IDENTITY_PROVIDER}),
    ],
)
def test_the_location_names_login_routes_and_sign_in_providers(
    url: str, markers: set[WallMarker]
) -> None:
    seen: set[WallMarker] = set()
    _walls._location(_At(url), seen)  # type: ignore[arg-type]

    assert seen == markers


# --------------------------------------------------------------------------- re-renders


class _Gone:
    """An element that went away between the count and its read (a re-render)."""

    def is_visible(self, *, timeout: float) -> bool:
        raise PlaywrightError("Timeout 1000ms exceeded")

    def get_attribute(self, name: str, *, timeout: float) -> str:
        raise PlaywrightError("Timeout 1000ms exceeded")

    def inner_text(self, *, timeout: float) -> str:
        raise PlaywrightError("Timeout 1000ms exceeded")


class _Shrunk:
    """A list counted at two, whose second element is gone when read."""

    def __init__(self, first: Any) -> None:  # noqa: ANN401
        self._first = first

    def count(self) -> int:
        return 2

    def nth(self, position: int) -> Any:  # noqa: ANN401
        return self._first if position == 0 else _Gone()


class _Visible:
    def is_visible(self, *, timeout: float) -> bool:
        return True

    def get_attribute(self, name: str, *, timeout: float) -> str | None:
        return None


def test_an_element_gone_between_count_and_read_is_skipped_not_fatal() -> None:
    class ShrinkingPage:
        def locator(self, selector: str) -> _Shrunk:
            return _Shrunk(_Visible())

    seen: set[WallMarker] = set()
    _walls._passwords(ShrinkingPage(), NO_DEADLINE, seen)  # type: ignore[arg-type]

    assert seen == {WallMarker.PASSWORD_FIELD}  # one visible, one skipped
    assert _walls._name(_Gone()) == ""  # type: ignore[arg-type]
    assert _walls._attribute(_Gone(), "type") is None  # type: ignore[arg-type]
    assert _walls._visible(_Gone()) is False  # type: ignore[arg-type]
