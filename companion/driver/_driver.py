"""The form driver: exactly ``read_form`` and ``fill_form``, one visible window at a time.

Each operation checks its URL before anything opens: the production floor (https on a public DNS
name), then the host policy. It takes the one-window slot without waiting (a second operation
gets ``driver_busy`` at once) and runs on its own non-daemon worker thread, where every
Playwright object is created and stays. The page's URL is checked again after it loads and
before every value is set, so a redirect or a refresh to another host stops with
``host_refused``.

A read closes its window when it ends. A page whose form controls or buttons sit in a child
frame is reported ``form_in_frame``; a main frame with no control, after a short wait for a
client-rendered form, is ``no_form``.

While a fill runs, the page is watched passively (``request``, ``framenavigated`` and ``popup``
events; nothing is intercepted). A request that is not a GET, a main-frame navigation or a popup
stops the fill at once with ``page_acted``, records what happened (method and host only), and
carries the plain notice that the page may have sent the form. A fill returns as soon as it
stops and hands the window to Bruno; the worker keeps the slot until he closes the window or
the companion stops, and says so on stderr when the stop closes it.

Every operation has a deadline under the container client's timeout; on it, a fill returns what
it set with ``deadline``. Every failure is a closed :class:`~propulse.domain.driver.DriverStatus`;
no exception leaves.
"""

import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from playwright.sync_api import Browser, Frame, Page, Request
from playwright.sync_api import Error as PlaywrightError

from companion import console
from companion.driver._dom import (
    Budget,
    DeadlineError,
    form_in_frame,
    read_controls,
    survey_submit_controls,
    wait_for_a_control,
)
from companion.driver._fill import WindowClosedError, fill_entry
from companion.driver._launch import BrowserChannelError, BrowserLauncher
from companion.driver._policy import HostFloor, HostPolicy, origin_of, production_floor
from propulse.domain.driver import (
    BROWSER_REMEDY,
    CHANNEL_REMEDY,
    PAGE_ACTED_NOTICE,
    DeclinedControl,
    DriverStatus,
    FilledControl,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
    PageAction,
    PageActionKind,
    request_host,
)

NAVIGATION_TIMEOUT_MS: Final = 30_000
"""How long a page may take to load before the operation ends ``navigation_failed``."""
OPERATION_DEADLINE_SECONDS: Final = 150.0
"""Each operation's deadline, well under the container client's 180 s timeout."""
DEADLINE_GRACE_SECONDS: Final = 10.0
"""How long past the deadline the caller waits for a worker stuck in one browser call."""
SETTLE_MS: Final = 250
"""How long the page is given, after each value is set, for its scripts' effects to show."""
POLL_SECONDS: Final = 0.25
"""How often a handed-over window is checked for being closed, or the companion stopping."""
STOP_JOIN_SECONDS: Final = 10.0
"""How long the companion waits, when it stops, for the driver to close its window."""
HANDED_OVER_CLOSING: Final = (
    "propulse companion: closing the form window handed over after a fill; "
    "anything not submitted in it is lost"
)
_OBSERVED_EVENTS: Final = ("request", "framenavigated", "popup")

type _Fallback[R] = Callable[[DriverStatus, str | None], R]
type _Job[R] = Callable[[Page], tuple[R, bool]]


class DriverStop:
    """The companion's stop: it closes a handed-over window and waits for the driver."""

    def __init__(self) -> None:
        """Create an unset stop with no worker yet."""
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._workers: list[threading.Thread] = []

    def is_set(self) -> bool:
        """Whether the companion is stopping."""
        return self._event.is_set()

    def wait(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for the stop; whether it came."""
        return self._event.wait(timeout)

    def track(self, worker: threading.Thread) -> None:
        """Remember ``worker``, so :meth:`close` waits for it."""
        with self._lock:
            self._workers = [*(t for t in self._workers if t.is_alive()), worker]

    def close(self, timeout: float = STOP_JOIN_SECONDS) -> None:
        """Stop the driver and wait, up to ``timeout`` seconds, for its windows to close."""
        self._event.set()
        deadline = time.monotonic() + timeout
        with self._lock:
            workers = list(self._workers)
        for worker in workers:
            worker.join(max(0.0, deadline - time.monotonic()))


class _NavigationError(Exception):
    """The page did not load, landed on a refused host, or the window was closed."""

    def __init__(self, status: DriverStatus) -> None:
        super().__init__(status.value)
        self.status = status


@dataclass
class _Op[R]:
    """One operation's hand-off between the worker and the caller."""

    ready: threading.Event = field(default_factory=threading.Event)
    box: list[R] = field(default_factory=list)
    abandoned: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def give(self, result: R) -> bool:
        """Hand ``result`` over; ``False`` when the caller already gave up waiting."""
        with self.lock:
            if not self.box:
                self.box.append(result)
            return not self.abandoned


class _Watch:
    """Passive observation of what the page does by itself while a form is filled."""

    def __init__(self, page: Page) -> None:
        self.armed = False
        self.actions: list[PageAction] = []
        page.on("request", self._request)
        page.on("framenavigated", self._navigated)
        page.on("popup", self._popup)

    def _record(self, kind: PageActionKind, url: str, method: str | None = None) -> None:
        if self.armed:
            self.actions.append(PageAction(kind=kind, method=method, host=request_host(url)))

    def _request(self, request: Request) -> None:
        if request.method != "GET":
            self._record(PageActionKind.REQUEST, request.url, request.method)

    def _navigated(self, frame: Frame) -> None:
        if frame.parent_frame is None:
            self._record(PageActionKind.NAVIGATION, frame.url)

    def _popup(self, popup: Page) -> None:
        self._record(PageActionKind.POPUP, popup.url)


def _closed_or(page: Page, status: DriverStatus) -> DriverStatus:
    return DriverStatus.WINDOW_CLOSED if page.is_closed() else status


@dataclass(frozen=True)
class _Context:
    """What a job needs besides the page: the admission check, the deadline, the upload root."""

    admits: Callable[[str], bool]
    budget: Budget
    upload_root: Path | None


def _navigate(page: Page, url: str, context: _Context) -> None:
    """Load ``url``, wait for the load event, and check where the page landed.

    Raises:
        _NavigationError: The load failed, answered an HTTP error, landed on a refused host,
            or the window closed.
    """
    try:
        response = page.goto(url, wait_until="load", timeout=NAVIGATION_TIMEOUT_MS)
    except PlaywrightError as error:
        raise _NavigationError(_closed_or(page, DriverStatus.NAVIGATION_FAILED)) from error
    if not context.admits(page.url):
        raise _NavigationError(DriverStatus.HOST_REFUSED)
    if response is not None and not response.ok:
        raise _NavigationError(DriverStatus.NAVIGATION_FAILED)


def _read(page: Page, url: str, host: str, context: _Context) -> tuple[ObservedForm, bool]:
    """Read the form at ``url``; the window is never handed over after a read."""
    try:
        _navigate(page, url, context)
        controls = read_controls(page, context.budget)
        if not controls.controls:
            wait_for_a_control(page)
            controls = read_controls(page, context.budget)
        submits = survey_submit_controls(page, context.budget)
        framed = form_in_frame(page)
    except _NavigationError as stopped:
        return ObservedForm(host=host, status=stopped.status), False
    except DeadlineError:
        return ObservedForm(host=host, status=DriverStatus.DEADLINE), False
    except PlaywrightError:
        return ObservedForm(host=host, status=_closed_or(page, DriverStatus.FAILED)), False
    status = DriverStatus.OK
    if framed:
        status = DriverStatus.FORM_IN_FRAME
    elif not controls.controls:
        status = DriverStatus.NO_FORM
    form = ObservedForm(
        host=host,
        status=status,
        controls=controls.controls,
        controls_truncated=controls.truncated,
        submit_controls=submits.controls,
        submit_controls_truncated=submits.truncated,
    )
    return form, False


def _set_entries(
    page: Page, plan: FillPlan, context: _Context, watch: _Watch
) -> tuple[DriverStatus, list[FilledControl], list[DeclinedControl]]:
    """Set each entry in turn, stopping at the first sign the fill must not go on."""
    filled: list[FilledControl] = []
    declined: list[DeclinedControl] = []
    for entry in plan.entries:
        try:
            context.budget.guard()
            if watch.actions:
                return DriverStatus.PAGE_ACTED, filled, declined
            if not context.admits(page.url):
                return DriverStatus.HOST_REFUSED, filled, declined
            outcome = fill_entry(page, entry, context.upload_root)
            if isinstance(outcome, FilledControl):
                filled.append(outcome)
            else:
                declined.append(outcome)
            page.wait_for_timeout(SETTLE_MS)
        except DeadlineError:
            return DriverStatus.DEADLINE, filled, declined
        except WindowClosedError:
            return DriverStatus.WINDOW_CLOSED, filled, declined
        except PlaywrightError:
            return _closed_or(page, DriverStatus.FAILED), filled, declined
    if watch.actions:
        return DriverStatus.PAGE_ACTED, filled, declined
    return _closed_or(page, DriverStatus.OK), filled, declined


def _fill(page: Page, plan: FillPlan, host: str, context: _Context) -> tuple[FillResult, bool]:
    """Enumerate the submit-like controls, then set each entry while watching the page."""
    watch = _Watch(page)
    try:
        _navigate(page, plan.url, context)
        watch.armed = True
        survey = survey_submit_controls(page, context.budget)  # before the first value is set
    except _NavigationError as stopped:
        return FillResult(host=host, status=stopped.status), False
    except DeadlineError:
        return FillResult(host=host, status=DriverStatus.DEADLINE), False
    except PlaywrightError:
        return FillResult(host=host, status=_closed_or(page, DriverStatus.FAILED)), False
    status, filled, declined = _set_entries(page, plan, context, watch)
    acted = status is DriverStatus.PAGE_ACTED
    result = FillResult(
        host=host,
        status=status,
        filled=tuple(filled),
        declined=tuple(declined),
        submit_controls=survey.controls,
        submit_controls_truncated=survey.truncated,
        page_actions=tuple(watch.actions),
        notice=PAGE_ACTED_NOTICE if acted else None,
    )
    return result, status in {DriverStatus.OK, DriverStatus.PAGE_ACTED}


class FormDriver:
    """Drives a visible browser on an admitted host; it can read and fill, never submit."""

    def __init__(  # noqa: PLR0913 - constructor seams, none of which can submit
        self,
        policy: HostPolicy,
        *,
        launcher: BrowserLauncher,
        stop: DriverStop | None = None,
        upload_root: Path | None = None,
        floor: HostFloor = production_floor,
        deadline_seconds: float = OPERATION_DEADLINE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        poll_seconds: float = POLL_SECONDS,
    ) -> None:
        """Wire the driver; nothing is launched until an operation runs.

        Args:
            policy: Whether a scheme, host and port may be opened; ``REFUSE_ALL`` in production
                until story 6.2.
            launcher: Opens the visible browser for one operation (``visible_launcher``).
            stop: The companion's stop: a handed-over window is then closed.
            upload_root: The only directory files are uploaded from (the export directory);
                ``None`` declines every upload.
            floor: The fixed check before the policy: https on a public DNS name. Only tests
                replace it, to reach their loopback fixture server.
            deadline_seconds: Each operation's deadline.
            clock: The monotonic clock the deadline is read on.
            poll_seconds: How often a handed-over window is checked.
        """
        self._policy = policy
        self._launcher = launcher
        self._stop = DriverStop() if stop is None else stop
        self._upload_root = upload_root
        self._floor = floor
        self._deadline_seconds = deadline_seconds
        self._clock = clock
        self._poll_seconds = poll_seconds
        self._slot = threading.Lock()
        self._worker: threading.Thread | None = None

    def read_form(self, request: FormRequest) -> ObservedForm:
        """Open the form at ``request.url``, read its controls and submit-like controls, close.

        Args:
            request: The form's URL.

        Returns:
            The observed form, or the named status that stopped the read.
        """
        host = request_host(request.url)

        def fallback(status: DriverStatus, remedy: str | None) -> ObservedForm:
            return ObservedForm(host=host, status=status, remedy=remedy)

        if not self._admits(request.url):
            return fallback(DriverStatus.HOST_REFUSED, None)
        return self._run(lambda page, ctx: _read(page, request.url, host, ctx), fallback)

    def fill_form(self, plan: FillPlan) -> FillResult:
        """Open the form at ``plan.url``, set each entry, and hand the window to Bruno.

        Args:
            plan: The form's URL and the values to set, by control reference.

        Returns:
            What was set and declined, with the untouched submit-like controls, as soon as
            the fill stops; the window stays open, holding the slot, until Bruno closes it or
            the companion stops.
        """
        host = request_host(plan.url)

        def fallback(status: DriverStatus, remedy: str | None) -> FillResult:
            return FillResult(host=host, status=status, remedy=remedy)

        if not self._admits(plan.url):
            return fallback(DriverStatus.HOST_REFUSED, None)
        return self._run(lambda page, ctx: _fill(page, plan, host, ctx), fallback)

    def _admits(self, url: str) -> bool:
        origin = origin_of(url)
        try:
            return (
                origin is not None
                and self._floor(origin)
                and self._policy(origin.scheme, origin.host, origin.port)
            )
        except Exception:  # a broken floor or policy refuses: fail closed
            return False

    def _run[R](self, job: Callable[[Page, _Context], tuple[R, bool]], fallback: _Fallback[R]) -> R:
        """Run ``job`` on a fresh worker thread holding the slot; ``driver_busy`` when taken."""
        if not self._slot.acquire(blocking=False):
            return fallback(DriverStatus.DRIVER_BUSY, None)
        context = _Context(
            self._admits,
            Budget(self._clock() + self._deadline_seconds, self._clock),
            self._upload_root,
        )
        op: _Op[R] = _Op()
        worker = threading.Thread(
            target=self._work,
            args=(lambda page: job(page, context), fallback, op),
            name="propulse-form-driver",
            daemon=False,
        )
        try:
            worker.start()
        except RuntimeError:
            self._slot.release()
            return fallback(DriverStatus.FAILED, None)
        self._worker = worker
        self._stop.track(worker)
        if not op.ready.wait(self._deadline_seconds + DEADLINE_GRACE_SECONDS):
            with op.lock:
                if not op.box:
                    op.abandoned = True  # the worker closes the window when it comes back
                    return fallback(DriverStatus.DEADLINE, None)
        return op.box[0] if op.box else fallback(DriverStatus.FAILED, None)

    def _work[R](self, job: _Job[R], fallback: _Fallback[R], op: _Op[R]) -> None:
        """The worker: launch, open a fresh context, run ``job``, hold or close, release."""
        try:
            with ExitStack() as stack:
                try:
                    browser = stack.enter_context(self._launcher())
                except BrowserChannelError:
                    op.give(fallback(DriverStatus.DRIVER_UNAVAILABLE, CHANNEL_REMEDY))
                    return
                except Exception:  # no channel installed, no Playwright driver, a refused launch
                    op.give(fallback(DriverStatus.DRIVER_UNAVAILABLE, BROWSER_REMEDY))
                    return
                self._operate(browser, job, op)
        except Exception:  # closing the browser failed: the result, if any, stands
            op.give(fallback(DriverStatus.FAILED, None))
        finally:
            op.give(fallback(DriverStatus.FAILED, None))  # a no-op when a result was given
            self._slot.release()
            op.ready.set()

    def _operate[R](self, browser: Browser, job: _Job[R], op: _Op[R]) -> None:
        context = browser.new_context(accept_downloads=False)
        try:
            page = context.new_page()
            result, hand_over = job(page)
            waited = op.give(result)
            if hand_over and waited:
                op.ready.set()  # the caller has its result; the window is Bruno's now
                self._hold(page, browser)
        finally:
            context.close()

    def _hold(self, page: Page, browser: Browser) -> None:
        """Keep the handed-over window until it is closed or the companion stops."""
        while not page.is_closed() and browser.is_connected():
            if self._stop.wait(self._poll_seconds):
                console.say(HANDED_OVER_CLOSING)
                return
