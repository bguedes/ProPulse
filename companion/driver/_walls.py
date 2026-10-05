"""The wall check: a CAPTCHA, a login step or an account-creation step stops the driver (6.2).

It runs after every load, once the page shows a form control or a wall marker (or a short wait
has passed), and on a fill again before every value is set: in full before the first, and in a
light form (password fields, an identifier-first sign-in, the Workday account and sign-in
controls, the location) before each of the others. It only looks: locators, ``count``,
``get_attribute``, ``is_visible``, the ``inner_text`` of short named elements, the page's title
and URL, each frame's URL and the visibility of the element that holds it. It never touches,
never types and runs no script, and it reads no frame's content. An element that disappears
between a count and its read (a single-page app re-rendering) is skipped, never fatal.

- **CAPTCHA** (``captcha``): a visible frame, at any depth, on a known challenge endpoint
  (reCAPTCHA's anchor or challenge frame unless invisible, hCaptcha's checkbox or challenge,
  Cloudflare Turnstile, Arkose, DataDome, GeeTest, AWS WAF), a visible widget element
  (reCAPTCHA, hCaptcha, Turnstile, Friendly Captcha, PerimeterX/HUMAN, AWS WAF, GeeTest), or a
  whole-page interstitial (Cloudflare, Akamai). An invisible reCAPTCHA or hCaptcha is not a stop:
  it runs only on the submit, which is Bruno's, and is recorded as ``captcha_on_submit``
  (decision 4). Invisible means the badge, ``size=invisible``, hCaptcha's
  ``checkbox-invisible`` frame, or a site key carried by a button, an input, or an element with
  a ``data-callback`` (the submit-bound pattern).
- **Account creation** (``account_required``): a visible password input for a new password, two
  or more visible password inputs, or, when no single sign-in password is shown, a visible
  Workday create-account control or a control, heading or link named from the closed
  account-creation word list. The words are looked for inside the forms (or ``main`` when there
  is none) and dialogs, never in the page header, navigation or footer, and a name that also
  speaks of job alerts, a newsletter or a talent community is not an account step.
- **Login** (``login_required``): one visible password input, an identifier-first sign-in, a
  visible Workday sign-in control, a page on a known sign-in provider, or a login path (the last
  path segment, or a hash route, such as ``/login``; a company slug on an ATS board is not one).

When several are seen, the order is captcha, then account, then login. What was seen is named by
:class:`~propulse.domain.driver.WallMarker` values, never by page text.
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import Enum, auto
from typing import Final
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Locator, Page

from companion.driver._dom import ANY_CONTROL, Budget, clean
from propulse.domain.ats import AtsType
from propulse.domain.driver import DriverStatus, WallMarker
from propulse.domain.form_hosts import form_family_of, is_identity_host
from propulse.domain.hosts import is_on

WALL_TIMEOUT_MS: Final = 1_000
"""How long one read of the wall check waits on its element before skipping it."""
RENDER_WAIT_MS: Final = 3_000
"""How long the check waits, after a load, for a form control or a wall marker to appear."""
MAX_WALL_ELEMENTS: Final = 200
"""How many elements of one kind, in one scope, the check looks at."""
MAX_SCOPES: Final = 20
"""How many forms, main regions or dialogs the account-word check looks inside."""
MAX_WALL_NAME: Final = 80
"""A control, heading or link named longer than this is prose, not an account-creation step."""

CHALLENGE_WIDGETS: Final = (
    ".g-recaptcha, .h-captcha, .cf-turnstile, .frc-captcha, [data-sitekey], [id=px-captcha], "
    "awswaf-captcha, .geetest_holder, .geetest_captcha, .geetest_panel"
)
INVISIBLE_BADGE: Final = ".grecaptcha-badge"
SUBMIT_BOUND: Final = "xpath=self::*[self::button or self::input or @data-callback]"
"""A site key on a button, an input or an element with a callback runs on the submit."""
INTERSTITIAL: Final = (
    '[id=challenge-form], form[action*=__cf_chl], script[src*="/chl_page/"], '
    '[id=sec-if-cpt-container], [id=sec-cpt-if], script[src*="/_sec/cp_challenge/"], '
    'iframe[src*="/_sec/cp_challenge/"]'
)
"""Cloudflare's and Akamai's whole-page challenges."""
INTERSTITIAL_TITLES: Final = frozenset({"Just a moment...", "Just a moment…"})
RENDER_ANCHORS: Final = f"{ANY_CONTROL}, iframe, {CHALLENGE_WIDGETS}, {INTERSTITIAL}"
"""What a rendered page shows: a form control, a frame, a widget or an interstitial."""
PASSWORDS: Final = "input[type=password]"
NEW_PASSWORD: Final = "new-password"  # pragma: allowlist secret
USERNAME: Final = "username"
FIELDS: Final = "input"
OTHER_FIELDS: Final = "select, textarea"
NOT_FIELDS: Final = frozenset({"hidden", "submit", "button", "image", "reset", "checkbox", "radio"})
"""Inputs an identifier-first step may carry besides its one field (a remember-me box)."""
IDENTIFIER_NAME: Final = re.compile(r"e-?mail|user(?:name)?|login|identifier", re.IGNORECASE)
BUTTONS: Final = "button, input[type=submit], input[type=button], [role=button]"
NEXT_WORDS: Final = re.compile(r"\b(?:next|continue|continuer|suivant)\b", re.IGNORECASE)
ACCOUNT_CONTROLS: Final = (
    "[data-automation-id=createAccountLink], [data-automation-id=createAccountSubmitButton]"
)
SIGN_IN_CONTROLS: Final = "[data-automation-id=signInLink], [data-automation-id=signInSubmitButton]"
FORMS: Final = "form"
MAIN: Final = "main, [role=main]"
DIALOGS: Final = "dialog, [role=dialog]"
BODY: Final = "body"
NAMED_ELEMENTS: Final = (
    "h1, h2, h3, h4, h5, h6, [role=heading], button, input[type=submit], input[type=button], "
    "[role=button], a, [role=link]"
)
"""Where an account-creation step names itself: headings, buttons and links."""
PAGE_CHROME: Final = (
    "xpath=ancestor::*[self::header or self::footer or self::nav or @role='banner' "
    "or @role='contentinfo' or @role='navigation']"
)
"""The page's header, navigation and footer: never an account step."""
ACCOUNT_WORDS: Final = re.compile(
    r"\b(?:create\s+(?:an\s+|your\s+|a\s+new\s+)?account|sign[\s-]?up|register|"
    r"cr[ée]e[rz]\s+(?:un|mon|votre)\s+compte|inscription|"
    r"s['’]\s?inscrire|s['’]\s?enregistrer)\b",
    re.IGNORECASE,
)
"""The closed account-creation word list."""
NOT_ACCOUNT_WORDS: Final = re.compile(
    r"\b(?:job\s+alerts?|alertes?\s+(?:emploi|e-?mail)|newsletter|talent\s+community|"
    r"register\s+your\s+interest|communaut[ée]\s+de\s+talents)\b",
    re.IGNORECASE,
)
"""Alerts, newsletters and talent communities: a sign-up that is no account step."""
LOGIN_SEGMENTS: Final = frozenset(
    {"login", "log-in", "signin", "sign-in", "sso", "oauth", "auth", "login.aspx", "sign_in"}
)
LOGIN_SUFFIX: Final = "/users/sign_in"
SLUG_BOARDS: Final = frozenset(
    {AtsType.GREENHOUSE, AtsType.LEVER, AtsType.ASHBY, AtsType.SMARTRECRUITERS}
)
"""ATS families whose first path segment is the company's slug, never a login step."""
INVISIBLE: Final = "invisible"

_RECAPTCHA_FRAME: Final = re.compile(r"/recaptcha/(?:api2|enterprise)/(?:anchor|bframe)(?:/|$)")
_HCAPTCHA_FRAME: Final = re.compile(r"(?:^|[&#?])frame=(?:checkbox|challenge)(?:[&#]|$)")
_HCAPTCHA_INVISIBLE: Final = re.compile(r"(?:^|[&#?])frame=checkbox-invisible(?:[&#]|$)")
_INVISIBLE_SIZE: Final = re.compile(r"(?:^|[&#?])size=invisible(?:[&#]|$)")
_CHALLENGE_HOSTS: Final = frozenset({"challenges.cloudflare.com", "geo.captcha-delivery.com"})
_CHALLENGE_DOMAINS: Final = ("arkoselabs.com", "funcaptcha.com", "geetest.com")
_AWS_CAPTCHA_SUFFIX: Final = ".captcha.awswaf.com"
_HCAPTCHA_DOMAIN: Final = "hcaptcha.com"

_CAPTCHA_MARKERS: Final = frozenset(
    {WallMarker.CHALLENGE_FRAME, WallMarker.CHALLENGE_WIDGET, WallMarker.CHALLENGE_INTERSTITIAL}
)
_ACCOUNT_SIGNS: Final = frozenset({WallMarker.ACCOUNT_CONTROL, WallMarker.ACCOUNT_WORDS})
_LOGIN_MARKERS: Final = frozenset(
    {
        WallMarker.PASSWORD_FIELD,
        WallMarker.SIGN_IN_CONTROL,
        WallMarker.IDENTIFIER_FIRST,
        WallMarker.IDENTITY_PROVIDER,
        WallMarker.LOGIN_PATH,
    }
)


class _Frame(Enum):
    """What a frame URL is, as far as CAPTCHAs go."""

    CHALLENGE = auto()
    INVISIBLE = auto()
    OTHER = auto()


@dataclass(frozen=True)
class WallSurvey:
    """What the check saw, and the status it stops with (``None``: no wall, go on)."""

    status: DriverStatus | None
    markers: tuple[WallMarker, ...]


def _each(found: Locator, budget: Budget, limit: int = MAX_WALL_ELEMENTS) -> Iterator[Locator]:
    """The elements ``found`` matches, up to ``limit``, checking the deadline between them."""
    for position in range(min(found.count(), limit)):
        budget.guard()
        yield found.nth(position)


def _safely(read: Callable[[], bool]) -> bool:
    """``read()``, or ``False`` when its element went away meanwhile (a re-render)."""
    try:
        return read()
    except PlaywrightError:
        return False


def _visible(element: Locator) -> bool:
    return _safely(lambda: element.is_visible(timeout=WALL_TIMEOUT_MS))


def _attribute(element: Locator, name: str) -> str | None:
    try:
        value = element.get_attribute(name, timeout=WALL_TIMEOUT_MS)
    except PlaywrightError:
        return None
    return None if value is None else value.strip().lower()


def _name(element: Locator) -> str:
    """A button's, heading's or link's accessible name, or an empty string when it went away."""
    try:
        aria = element.get_attribute("aria-label", timeout=WALL_TIMEOUT_MS)
        if aria and aria.strip():
            return clean(aria)
        text = clean(element.inner_text(timeout=WALL_TIMEOUT_MS))
        if text:
            return text
        for fallback in ("value", "alt", "title"):
            value = element.get_attribute(fallback, timeout=WALL_TIMEOUT_MS)
            if value and value.strip():
                return clean(value)
    except PlaywrightError:
        return ""
    return ""


def wait_for_content(page: Page) -> None:
    """Give a client-rendered page a moment to show a control or a wall; quiet either way."""
    try:
        page.locator(RENDER_ANCHORS).first.wait_for(state="attached", timeout=RENDER_WAIT_MS)
    except PlaywrightError:
        return


def _frame_kind(url: str) -> _Frame:
    """Whether ``url`` is a CAPTCHA challenge frame, an invisible one, or neither."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return _Frame.OTHER
    tail = f"?{parts.query}#{parts.fragment}"
    invisible = _INVISIBLE_SIZE.search(tail) is not None
    if _RECAPTCHA_FRAME.search(parts.path):
        anchor = "/anchor" in parts.path
        return _Frame.INVISIBLE if anchor and invisible else _Frame.CHALLENGE
    if is_on(host, _HCAPTCHA_DOMAIN):
        if _HCAPTCHA_INVISIBLE.search(tail):
            return _Frame.INVISIBLE
        if _HCAPTCHA_FRAME.search(tail):
            return _Frame.INVISIBLE if invisible else _Frame.CHALLENGE
        return _Frame.OTHER
    if (
        host in _CHALLENGE_HOSTS
        or host.endswith(_AWS_CAPTCHA_SUFFIX)
        or any(is_on(host, domain) for domain in _CHALLENGE_DOMAINS)
    ):
        return _Frame.CHALLENGE
    return _Frame.OTHER


def _frame_visible(frame: Frame) -> bool:
    """Whether the element holding ``frame`` is shown (its content is never read)."""
    return _safely(lambda: frame.frame_element().is_visible())


def _submit_bound(element: Locator) -> bool:
    return _safely(lambda: element.locator(SUBMIT_BOUND).count() != 0)


def _frames(page: Page, budget: Budget, seen: set[WallMarker]) -> None:
    """Challenge frames at any depth: by URL, and visible by the element that holds each."""
    for frame in page.frames[1 : MAX_WALL_ELEMENTS + 1]:
        budget.guard()
        kind = _frame_kind(frame.url)
        if kind is _Frame.INVISIBLE:
            seen.add(WallMarker.CAPTCHA_ON_SUBMIT)
        elif kind is _Frame.CHALLENGE and _frame_visible(frame):
            seen.add(WallMarker.CHALLENGE_FRAME)


def _widgets(page: Page, budget: Budget, seen: set[WallMarker]) -> None:
    """Visible CAPTCHA widgets; an invisible or submit-bound one is only ``captcha_on_submit``."""
    for element in _each(page.locator(CHALLENGE_WIDGETS), budget):
        on_submit = _attribute(element, "data-size") == INVISIBLE or _submit_bound(element)
        if on_submit:
            seen.add(WallMarker.CAPTCHA_ON_SUBMIT)
        elif _visible(element):
            seen.add(WallMarker.CHALLENGE_WIDGET)
    if page.locator(INVISIBLE_BADGE).count() != 0:
        seen.add(WallMarker.CAPTCHA_ON_SUBMIT)


def _interstitial(page: Page, seen: set[WallMarker]) -> None:
    """A whole-page challenge: Cloudflare's or Akamai's challenge page, or its title."""
    try:
        title = clean(page.title())
    except PlaywrightError:
        title = ""
    if page.locator(INTERSTITIAL).count() != 0 or title in INTERSTITIAL_TITLES:
        seen.add(WallMarker.CHALLENGE_INTERSTITIAL)


def _passwords(page: Page, budget: Budget, seen: set[WallMarker]) -> None:
    """Visible password inputs: one is a login, two or a new password an account creation."""
    visible = 0
    for element in _each(page.locator(PASSWORDS), budget):
        if not _visible(element):
            continue
        visible += 1
        if NEW_PASSWORD in (_attribute(element, "autocomplete") or "").split():
            seen.add(WallMarker.NEW_PASSWORD_FIELD)
    if visible >= 2:  # noqa: PLR2004 - a password and its confirmation
        seen.add(WallMarker.NEW_PASSWORD_FIELD)
    elif visible == 1 and WallMarker.NEW_PASSWORD_FIELD not in seen:
        seen.add(WallMarker.PASSWORD_FIELD)


def _is_identifier(element: Locator) -> bool:
    if _attribute(element, "type") == "email":
        return True
    keys = (_attribute(element, "name") or "", _attribute(element, "id") or "")
    return any(IDENTIFIER_NAME.search(key) for key in keys)


def _identifier_first(page: Page, budget: Budget) -> bool:
    """One email or username field and a Next button, or a username ``autocomplete``."""
    fields: list[Locator] = []
    for element in _each(page.locator(FIELDS), budget):
        if not _visible(element):
            continue
        if USERNAME in (_attribute(element, "autocomplete") or "").split():
            return True
        if (_attribute(element, "type") or "text") not in NOT_FIELDS:
            fields.append(element)
    if len(fields) != 1 or not _is_identifier(fields[0]):
        return False
    if any(_visible(element) for element in _each(page.locator(OTHER_FIELDS), budget)):
        return False
    return any(
        _visible(button) and NEXT_WORDS.search(_name(button))
        for button in _each(page.locator(BUTTONS), budget)
    )


def _any_visible(page: Page, selector: str, budget: Budget) -> bool:
    return any(_visible(element) for element in _each(page.locator(selector), budget))


def _scopes(page: Page) -> list[Locator]:
    """Where an account step can name itself: the forms (else ``main``, else the body), dialogs."""
    forms = page.locator(FORMS)
    base = forms if forms.count() else page.locator(MAIN)
    dialogs = page.locator(DIALOGS)
    if base.count() == 0 and dialogs.count() == 0:
        base = page.locator(BODY)
    return [
        scope.nth(at) for scope in (base, dialogs) for at in range(min(scope.count(), MAX_SCOPES))
    ]


def _names_an_account_step(element: Locator) -> bool:
    if not _visible(element) or _safely(lambda: element.locator(PAGE_CHROME).count() != 0):
        return False
    name = _name(element)
    return (
        len(name) <= MAX_WALL_NAME
        and ACCOUNT_WORDS.search(name) is not None
        and NOT_ACCOUNT_WORDS.search(name) is None
    )


def _account_words(page: Page, budget: Budget) -> bool:
    """Whether a visible heading, button or link in a form, main region or dialog names one."""
    return any(
        _names_an_account_step(element)
        for scope in _scopes(page)
        for element in _each(scope.locator(NAMED_ELEMENTS), budget)
    )


def _is_login_path(path: str, family: AtsType | None) -> bool:
    segments = [segment for segment in path.lower().split("/") if segment]
    if not segments:
        return False
    if family in SLUG_BOARDS and len(segments) == 1:
        return False  # the board's company slug (``jobs.lever.co/auth``), not a login step
    return segments[-1] in LOGIN_SEGMENTS or path.lower().rstrip("/").endswith(LOGIN_SUFFIX)


def _location(page: Page, seen: set[WallMarker]) -> None:
    """A page on a sign-in provider, or on a login path or hash route."""
    try:
        parts = urlsplit(page.url)
        host = parts.hostname or ""
    except ValueError:
        return
    if host and is_identity_host(host):
        seen.add(WallMarker.IDENTITY_PROVIDER)
    family = form_family_of(host) if host else None
    hash_route = parts.fragment.split("?", 1)[0]
    if _is_login_path(parts.path, family) or (
        hash_route.startswith("/") and _is_login_path(hash_route, None)
    ):
        seen.add(WallMarker.LOGIN_PATH)


def _status(seen: set[WallMarker]) -> DriverStatus | None:
    """Captcha, then account, then login; one sign-in password makes account words a login."""
    if seen & _CAPTCHA_MARKERS:
        return DriverStatus.CAPTCHA
    signs_in = WallMarker.PASSWORD_FIELD in seen
    if WallMarker.NEW_PASSWORD_FIELD in seen or (seen & _ACCOUNT_SIGNS and not signs_in):
        return DriverStatus.ACCOUNT_REQUIRED
    if seen & _LOGIN_MARKERS:
        return DriverStatus.LOGIN_REQUIRED
    return None


def survey_walls(page: Page, budget: Budget, *, light: bool = False) -> WallSurvey:
    """Look for a CAPTCHA, an account-creation step or a login step on ``page``, read-only.

    Args:
        page: The page, loaded.
        budget: The operation's deadline.
        light: Only the checks run before each value after the first: password fields, an
            identifier-first sign-in, the Workday controls and the location.

    Raises:
        DeadlineError: The operation's deadline passed during the check.
        playwright.sync_api.Error: The page itself could not be read (the caller fails closed).
    """
    seen: set[WallMarker] = set()
    if not light:
        _frames(page, budget, seen)
        _widgets(page, budget, seen)
        _interstitial(page, seen)
    _passwords(page, budget, seen)
    if _identifier_first(page, budget):
        seen.add(WallMarker.IDENTIFIER_FIRST)
    if _any_visible(page, ACCOUNT_CONTROLS, budget):
        seen.add(WallMarker.ACCOUNT_CONTROL)
    if _any_visible(page, SIGN_IN_CONTROLS, budget):
        seen.add(WallMarker.SIGN_IN_CONTROL)
    if not light and _account_words(page, budget):
        seen.add(WallMarker.ACCOUNT_WORDS)
    _location(page, seen)
    return WallSurvey(_status(seen), tuple(marker for marker in WallMarker if marker in seen))
