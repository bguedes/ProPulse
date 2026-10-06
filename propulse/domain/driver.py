"""The form driver's boundary objects (AD-19, AD-30, ADR-0008): one owning model per shape.

The container builds a :class:`FormRequest` or a :class:`FillPlan`, the host companion's driver
answers with an :class:`ObservedForm` or a :class:`FillResult`, and the same models travel as
JSON over the loopback protocol (AD-29). The companion imports them; nothing here imports the
companion.

Nothing here can ask for a submit. A plan says which control gets which value and nothing else;
the only submit-related shapes are :class:`SubmitControl`, which records a control the driver
found and left alone (``touched`` is always ``False``), and the ``submit_controls`` lists that
carry them. A result never carries a typed value: only references, labels, kinds and, for an
upload, the file's name.

The driver has no submit operation, but a page's own script can act on the events a fill fires.
The driver declines controls that carry an inline ``on*`` handler, and it watches the page while
it fills: a request that is not a GET, a main-frame navigation or a popup stops the fill with
``page_acted``, records what happened as :class:`PageAction` entries, and carries
:data:`PAGE_ACTED_NOTICE`. A script attached with ``addEventListener`` cannot be seen beforehand;
it is detected after the fact.

Story 6.2 adds the refusals and the walls. A job board is refused by name
(``job_board_refused``, with ``refused_as`` naming the board), and a visible CAPTCHA challenge,
a login step or an account-creation step stops the driver (``captcha``, ``login_required``,
``account_required``). What was seen is named by closed :class:`WallMarker` values, never by page
text. :data:`CLIPBOARD_FALLBACK` is the one place that says an outcome leaves the offer on the
Copy Package path: every status but ``ok`` (AD-17).

Story 6.6 classifies those statuses for the Brief, on the server (AD-17):
:data:`FALLBACK_BANNERS` gives each one its :class:`BannerKind` and whether a retry or opening
the page in Bruno's own browser is offered (``page_acted`` is never retryable: a second fill
after a page acted could send twice), and :func:`remedy_code_of` turns the companion's English
remedy strings into a closed :class:`RemedyCode`, so that text never reaches the Brief.

Story 9.6 adds the handed-over window's closing (AD-29 as amended on 2026-10-05). A
:class:`FillPlan` may carry an opaque ``fill_ref``, minted by the container per fill; the
companion's existing ``status`` operation answers a :class:`CompanionStatus` listing each window
it handed over with that reference and its :class:`WindowState` (:class:`HandedOverWindow`),
under :data:`PROTOCOL_VERSION`. It is held in the companion's memory only, and reported, never
acted on: nothing here can mark an Application.
"""

from collections.abc import Mapping
from enum import StrEnum, unique
from types import MappingProxyType
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from propulse.domain.hosts import host_of

MAX_URL_LENGTH: Final = 2048
MAX_REFERENCE_LENGTH: Final = 1024
MAX_LABEL_LENGTH: Final = 500
MAX_VALUE_LENGTH: Final = 20_000
MAX_ENTRIES: Final = 200
MAX_CONTROLS: Final = 500
URL_SCHEMES: Final = ("http://", "https://")

BROWSER_REMEDY: Final = (
    "install Microsoft Edge (Windows) or Google Chrome (macOS, Linux), or set "
    "PROPULSE_BROWSER_CHANNEL to msedge or chrome in the shell that runs the companion"
)
"""The named remedy a ``driver_unavailable`` result carries when no browser could start."""

CHANNEL_REMEDY: Final = "unset or fix PROPULSE_BROWSER_CHANNEL: msedge or chrome"
"""The remedy when ``PROPULSE_BROWSER_CHANNEL`` names no supported browser."""

COMPANION_REMEDY: Final = (
    "start ProPulse with `uv run python -m companion start`, which serves the form driver"
)
"""The remedy when the container cannot reach the companion at all."""

PAGE_ACTED_NOTICE: Final = (
    "the page itself acted while the form was being filled and may have sent the form: "
    "check the employer's site before marking anything as submitted"
)
"""What a ``page_acted`` result says, plainly, to Bruno and in the audit."""

MAX_FILL_REF_LENGTH: Final = 64
MAX_HANDED_OVER: Final = 16
"""The most handed-over windows the companion's ``status`` remembers, newest last."""
PROTOCOL_VERSION: Final = 2
"""The companion protocol's version: 2 reports the handed-over windows in ``status`` (9.6)."""

Reference = Annotated[str, Field(min_length=1, max_length=MAX_REFERENCE_LENGTH)]
FillRef = Annotated[
    str, Field(min_length=1, max_length=MAX_FILL_REF_LENGTH, pattern=r"^[A-Za-z0-9_-]+$")
]
"""A fill's opaque reference (story 9.6): letters, digits, ``-`` and ``_``; it names nothing."""
Label = Annotated[str, Field(max_length=MAX_LABEL_LENGTH)]


@unique
class DriverStatus(StrEnum):
    """How a driver operation ended: a closed set; story 6.6 renders every one but ``ok``."""

    OK = "ok"
    HOST_REFUSED = "host_refused"
    DRIVER_BUSY = "driver_busy"
    DRIVER_UNAVAILABLE = "driver_unavailable"
    NAVIGATION_FAILED = "navigation_failed"
    WINDOW_CLOSED = "window_closed"
    FAILED = "failed"
    DEADLINE = "deadline"
    """The operation ran out of time; a fill reports what it set before."""
    PAGE_ACTED = "page_acted"
    """During a fill the page sent a request that is not a GET, navigated or opened a popup."""
    FORM_IN_FRAME = "form_in_frame"
    """The page holds form or submit controls inside a frame, which is not driven yet."""
    NO_FORM = "no_form"
    """The main frame holds no form control, even after waiting for a client-rendered form."""
    JOB_BOARD_REFUSED = "job_board_refused"
    """The URL, or a page reached from it, is a job board: refused by name, ``refused_as`` set."""
    CAPTCHA = "captcha"
    """The page shows a visible CAPTCHA challenge; it is never answered, and nothing is set."""
    LOGIN_REQUIRED = "login_required"
    """The page asks to sign in, or landed on a sign-in provider; nothing is set."""
    ACCOUNT_REQUIRED = "account_required"
    """The page asks to create an account; nothing is set and no account is created."""


CLIPBOARD_FALLBACK: Final[frozenset[DriverStatus]] = frozenset(
    status for status in DriverStatus if status is not DriverStatus.OK
)
"""Every outcome that leaves the offer on the Copy Package path: all but ``ok`` (AD-17)."""


@unique
class WallMarker(StrEnum):
    """What the wall check saw on a page: a closed name, never page text."""

    CHALLENGE_FRAME = "challenge_frame"
    """A visible frame on a known CAPTCHA challenge endpoint."""
    CHALLENGE_WIDGET = "challenge_widget"
    """A visible CAPTCHA widget element."""
    CHALLENGE_INTERSTITIAL = "challenge_interstitial"
    """A whole-page challenge (a Cloudflare interstitial)."""
    CAPTCHA_ON_SUBMIT = "captcha_on_submit"
    """An invisible CAPTCHA, which runs only when Bruno submits: not a stop."""
    PASSWORD_FIELD = "password_field"  # pragma: allowlist secret
    """Exactly one visible password input, for a current password: a sign-in step."""
    NEW_PASSWORD_FIELD = "new_password_field"  # pragma: allowlist secret
    """A password input for a new password, or two password inputs."""
    ACCOUNT_CONTROL = "account_control"
    """A visible Workday create-account control."""
    ACCOUNT_WORDS = "account_words"
    """A control, heading or link named from the closed account-creation word list."""
    SIGN_IN_CONTROL = "sign_in_control"
    """A visible Workday sign-in control."""
    IDENTIFIER_FIRST = "identifier_first"
    """An identifier-first sign-in: one email or username field and a Next or Continue button,
    or a visible field whose ``autocomplete`` names a username."""
    IDENTITY_PROVIDER = "identity_provider"
    """The page landed on a known sign-in provider."""
    LOGIN_PATH = "login_path"
    """The page's path is a login path (``/login``, ``/signin``, ``/sso`` and the rest)."""


WALL_STATUSES: Final = frozenset(
    {DriverStatus.CAPTCHA, DriverStatus.ACCOUNT_REQUIRED, DriverStatus.LOGIN_REQUIRED}
)
"""The statuses a wall stops with, in no particular order (the precedence is the driver's)."""


@unique
class ControlKind(StrEnum):
    """What an observed form control is, as far as the driver can tell without running script."""

    TEXT = "text"
    EMAIL = "email"
    TEL = "tel"
    URL = "url"
    NUMBER = "number"
    DATE = "date"
    TEXTAREA = "textarea"
    SELECT = "select"
    FILE = "file"
    RADIO = "radio"
    CHECKBOX = "checkbox"
    PASSWORD = "password"  # pragma: allowlist secret
    CUSTOM = "custom"
    """A custom widget (an ARIA combobox, a styled div): read, never driven."""
    OTHER = "other"


@unique
class WidgetRole(StrEnum):
    """What a custom widget is, by its ARIA role (story 6.4); it is read, never driven."""

    TEXTBOX = "textbox"
    EDITABLE = "editable"
    """A ``contenteditable`` element with no ARIA role."""
    COMBOBOX = "combobox"
    LISTBOX = "listbox"
    RADIO = "radio"
    CHECKBOX = "checkbox"
    SWITCH = "switch"
    OTHER = "other"


@unique
class FilledKind(StrEnum):
    """How a control was set: typed, selected, uploaded, or a native radio or checkbox set."""

    TEXT = "text"
    SELECT = "select"
    FILE = "file"
    CHOICE = "choice"


@unique
class DeclineReason(StrEnum):
    """Why a plan entry was left alone; nothing was called on its control."""

    MISSING = "missing"
    CUSTOM_WIDGET = "custom_widget"
    ACTION_CONTROL = "action_control"
    """The control is submit-like: a button, a link, a submit or image input."""
    CREDENTIAL = "credential"
    NOT_FILLABLE = "not_fillable"
    NOT_PLAIN_CHOICE = "not_plain_choice"
    """Not a plain native radio or checkbox: another type spelling, a role, a form override
    attribute, or an enclosing button or link."""
    PAGE_SCRIPT_ATTACHED = "page_script_attached"
    """The control, an ancestor or its form carries an inline ``on*`` handler."""
    IN_SHADOW_ROOT = "in_shadow_root"
    """The control lives in a shadow root, where the ancestor checks cannot see."""
    CONTROL_CHANGED = "control_changed"
    """The control's label or kind is no longer what the read saw."""
    INVALID_VALUE = "invalid_value"
    FILL_FAILED = "fill_failed"


@unique
class PageActionKind(StrEnum):
    """What the page itself did while a form was being filled."""

    REQUEST = "request"
    NAVIGATION = "navigation"
    POPUP = "popup"


@unique
class SubmitKind(StrEnum):
    """The shape of a submit-like control the driver found (and never touched)."""

    BUTTON = "button"
    """A ``<button>`` with no type, ``type=submit``, or a name from the submit-word list."""
    INPUT = "input"
    """An ``<input type=submit>``."""
    IMAGE = "image"
    """An ``<input type=image>``."""
    INPUT_BUTTON = "input_button"
    """An ``<input type=button|reset>`` whose name matches the submit-word list."""
    ROLE_BUTTON = "role_button"
    ROLE_LINK = "role_link"
    LINK = "link"
    FORM_ACTION = "form_action"
    """A ``<form>``'s ``action`` target, recorded and never requested."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


@unique
class BannerKind(StrEnum):
    """How the Brief renders a status other than ``ok`` (story 6.6): a closed set."""

    DANGER = "danger"
    """The page may have acted on its own: check the employer's site before marking."""
    TRANSIENT = "transient"
    """Pressing again may work."""
    WALL = "wall"
    """A human step on the employer's site: a CAPTCHA, a sign-in, an account."""
    REFUSAL = "refusal"
    """ProPulse will not drive this page."""


class FallbackBanner(_Frozen):
    """The banner of one status: its kind, and which affordances it offers besides the copy.

    Attributes:
        kind: How it reads.
        retry: Whether pressing the same action again may change the outcome.
        open_page: Whether opening the employer's page in Bruno's own browser is offered.
    """

    kind: BannerKind
    retry: bool
    open_page: bool


_DANGER: Final = FallbackBanner(kind=BannerKind.DANGER, retry=False, open_page=True)
_TRANSIENT: Final = FallbackBanner(kind=BannerKind.TRANSIENT, retry=True, open_page=True)
_WALL: Final = FallbackBanner(kind=BannerKind.WALL, retry=False, open_page=True)
_REFUSED: Final = FallbackBanner(kind=BannerKind.REFUSAL, retry=False, open_page=True)

FALLBACK_BANNERS: Final[Mapping[DriverStatus, FallbackBanner]] = MappingProxyType(
    {
        DriverStatus.PAGE_ACTED: _DANGER,
        DriverStatus.DRIVER_UNAVAILABLE: _TRANSIENT,
        DriverStatus.DRIVER_BUSY: _TRANSIENT,
        DriverStatus.WINDOW_CLOSED: _TRANSIENT,
        DriverStatus.NAVIGATION_FAILED: _TRANSIENT,
        DriverStatus.DEADLINE: _TRANSIENT,
        DriverStatus.FAILED: _TRANSIENT,
        DriverStatus.CAPTCHA: _WALL,
        DriverStatus.LOGIN_REQUIRED: _WALL,
        DriverStatus.ACCOUNT_REQUIRED: _WALL,
        DriverStatus.FORM_IN_FRAME: _REFUSED,
        DriverStatus.NO_FORM: _REFUSED,
        DriverStatus.HOST_REFUSED: _REFUSED,
        DriverStatus.JOB_BOARD_REFUSED: _REFUSED,
    }
)
"""The banner of every status in :data:`CLIPBOARD_FALLBACK` (a test keeps the keys equal).

A retry only where pressing again can change the outcome; a wall, a frame or a page without a
form meets the same stop in a fresh context. ``page_acted`` is never retried. Every banner
offers the employer's page as a plain link (the Brief shows it only for an http or https apply
URL): the app never drives, fills nor watches that page. A pre-fill that ``failed`` without
reporting what it typed loses its retry (:func:`propulse.domain.prefill.outcome_banner`)."""


def banner_of(status: DriverStatus | None) -> FallbackBanner | None:
    """The banner of ``status``; ``None`` for ``ok`` or an operation that never reached it."""
    return None if status is None else FALLBACK_BANNERS.get(status)


@unique
class RemedyCode(StrEnum):
    """What resolves a ``driver_unavailable``, as a closed code the Brief words in French."""

    BROWSER_MISSING = "browser_missing"
    CHANNEL_INVALID = "channel_invalid"
    COMPANION_DOWN = "companion_down"


_REMEDY_CODES: Final[Mapping[str, RemedyCode]] = MappingProxyType(
    {
        BROWSER_REMEDY: RemedyCode.BROWSER_MISSING,
        CHANNEL_REMEDY: RemedyCode.CHANNEL_INVALID,
        COMPANION_REMEDY: RemedyCode.COMPANION_DOWN,
    }
)


def remedy_code_of(remedy: str | None) -> RemedyCode | None:
    """The closed code of one of the three remedy constants; ``None`` for anything else."""
    return None if remedy is None else _REMEDY_CODES.get(remedy)


def _refused_as_matches(status: DriverStatus, refused_as: str | None) -> None:
    if (status is DriverStatus.JOB_BOARD_REFUSED) != (refused_as is not None):
        raise ValueError("refused_as is set exactly when the status is job_board_refused")


def _checked_url(value: str) -> str:
    url = value.strip()
    if not url.lower().startswith(URL_SCHEMES) or not host_of(url):
        raise ValueError("must be an http or https URL with a host")
    return url


class FormRequest(_Frozen):
    """Read the form at ``url``."""

    url: str = Field(max_length=MAX_URL_LENGTH)

    @field_validator("url")
    @classmethod
    def _is_http(cls, value: str) -> str:
        return _checked_url(value)


class ObservedControl(_Frozen):
    """One form control as read: never its current value.

    ``group`` is the ``name`` of a radio or checkbox, and ``group_label`` the accessible name of
    its ``fieldset`` legend or of an enclosing ``role=radiogroup`` or ``role=group``, else, for a
    named native radio, the nearest preceding heading, standalone label or paragraph (story
    6.4); both are ``None`` for any other control. ``widget`` is a custom widget's role.
    ``accept`` is a file input's ``accept`` attribute, as written (story 6.5 picks the CV
    format the form takes from it); ``None`` for any other control or without one.
    """

    reference: Reference
    label: Label
    kind: ControlKind
    required: bool = False
    maxlength: int | None = Field(default=None, ge=0)
    group: Label | None = None
    group_label: Label | None = None
    widget: WidgetRole | None = None
    accept: Label | None = None


class SubmitControl(_Frozen):
    """A submit-like control found before anything was set; always untouched."""

    label: Label
    kind: SubmitKind
    touched: Literal[False] = False


class PageAction(_Frozen):
    """One thing the page did during a fill: a method and a host, never a body or a query."""

    kind: PageActionKind
    method: str | None = Field(default=None, max_length=16)
    host: str = Field(default="", max_length=MAX_URL_LENGTH)


class ObservedForm(_Frozen):
    """What ``read_form`` saw, or why it saw nothing."""

    host: str = Field(max_length=MAX_URL_LENGTH)
    status: DriverStatus
    controls: tuple[ObservedControl, ...] = Field(default=(), max_length=MAX_CONTROLS)
    controls_truncated: bool = False
    submit_controls: tuple[SubmitControl, ...] = Field(default=(), max_length=MAX_CONTROLS)
    submit_controls_truncated: bool = False
    remedy: str | None = None
    refused_as: str | None = Field(default=None, max_length=MAX_URL_LENGTH)
    """The job board a ``job_board_refused`` read was refused as (``linkedin.com``)."""
    wall_markers: tuple[WallMarker, ...] = Field(default=(), max_length=len(WallMarker))
    """What the wall check saw: the markers of a wall, or ``captcha_on_submit`` alone."""
    page_url: str | None = Field(default=None, max_length=MAX_URL_LENGTH)
    """The URL of the page the controls were read on (story 6.4: a redirect is told apart
    from the requested form); never stored nor audited."""

    @model_validator(mode="after")
    def _refused_as_with_its_status(self) -> "ObservedForm":
        _refused_as_matches(self.status, self.refused_as)
        return self


class FillEntry(_Frozen):
    """Set the control ``reference`` to ``value`` (``true``/``false`` for a radio or checkbox).

    ``label`` and ``kind`` are what the read saw; the driver declines the entry as
    ``control_changed`` when the control it finds no longer matches them.
    """

    reference: Reference
    label: Label
    kind: ControlKind
    value: str = Field(max_length=MAX_VALUE_LENGTH)


class FillPlan(_Frozen):
    """Fill the form at ``url`` with ``entries``; there is no field that could ask for more.

    ``fill_ref`` is the fill's opaque reference (story 9.6): the companion only reports it back
    with the handed-over window's state; it asks for nothing.
    """

    url: str = Field(max_length=MAX_URL_LENGTH)
    entries: tuple[FillEntry, ...] = Field(default=(), max_length=MAX_ENTRIES)
    fill_ref: FillRef | None = None

    @field_validator("url")
    @classmethod
    def _is_http(cls, value: str) -> str:
        return _checked_url(value)


class FilledControl(_Frozen):
    """A control the driver set: where and how, never the value (an upload names its file)."""

    reference: Reference
    label: Label
    kind: FilledKind
    file_name: str | None = Field(default=None, max_length=MAX_LABEL_LENGTH)


class DeclinedControl(_Frozen):
    """A plan entry the driver left alone, and why."""

    reference: Reference
    label: Label
    reason: DeclineReason


class FillResult(_Frozen):
    """What ``fill_form`` set, what it declined, and the submit controls it left untouched.

    ``page_actions`` and ``notice`` are set when the page itself acted during the fill.
    """

    host: str = Field(max_length=MAX_URL_LENGTH)
    status: DriverStatus
    filled: tuple[FilledControl, ...] = Field(default=(), max_length=MAX_ENTRIES)
    declined: tuple[DeclinedControl, ...] = Field(default=(), max_length=MAX_ENTRIES)
    submit_controls: tuple[SubmitControl, ...] = Field(default=(), max_length=MAX_CONTROLS)
    submit_controls_truncated: bool = False
    page_actions: tuple[PageAction, ...] = Field(default=(), max_length=MAX_ENTRIES)
    notice: str | None = None
    remedy: str | None = None
    refused_as: str | None = Field(default=None, max_length=MAX_URL_LENGTH)
    """The job board a ``job_board_refused`` fill was refused as (``linkedin.com``)."""
    wall_markers: tuple[WallMarker, ...] = Field(default=(), max_length=len(WallMarker))
    """What the wall check saw: the markers of a wall, or ``captcha_on_submit`` alone."""

    @model_validator(mode="after")
    def _refused_as_with_its_status(self) -> "FillResult":
        _refused_as_matches(self.status, self.refused_as)
        return self


@unique
class WindowState(StrEnum):
    """Whether a handed-over window is still open (story 9.6).

    The companion reports ``open`` or ``closed`` only; ``unknown`` is the container's word for a
    companion it could not read, or one too old to report windows: it means keep waiting.
    """

    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class HandedOverWindow(_Frozen):
    """A window a fill handed over, as the companion's ``status`` reports it (story 9.6).

    Only the reference and the state travel: the host and the closing time stay in the
    companion's memory.

    Attributes:
        fill_ref: The fill's opaque reference, as the container sent it in ``fill_form``.
        state: Open, or closed (by Bruno, the browser or the companion's stop).
    """

    fill_ref: FillRef
    state: WindowState

    @model_validator(mode="after")
    def _reported_states_only(self) -> "HandedOverWindow":
        if self.state is WindowState.UNKNOWN:
            raise ValueError("the companion reports a window open or closed")
        return self


class CompanionStatus(_Frozen):
    """What the companion's ``status`` operation answers: running, its protocol, its windows.

    ``protocol`` is :data:`PROTOCOL_VERSION` from a companion that reports windows; a reply
    without it (an older companion) is read as knowing nothing of any window. The list is held
    in the companion's memory only, newest last, at most :data:`MAX_HANDED_OVER` long; a
    restarted companion lists none.
    """

    status: Literal["running"] = "running"
    protocol: int | None = Field(default=None, ge=1)
    handed_over: tuple[HandedOverWindow, ...] = Field(default=(), max_length=MAX_HANDED_OVER)

    @property
    def reports_windows(self) -> bool:
        """Whether this companion speaks a protocol that reports handed-over windows."""
        return self.protocol is not None and self.protocol >= PROTOCOL_VERSION

    def window(self, fill_ref: str) -> HandedOverWindow | None:
        """The latest window handed over for ``fill_ref``; ``None`` when none is listed."""
        found = [item for item in self.handed_over if item.fill_ref == fill_ref]
        return found[-1] if found else None


def request_host(url: str) -> str:
    """The host a result names for ``url``: its parsed host, or an empty string."""
    return host_of(url.strip()) or ""
