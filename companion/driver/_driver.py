"""The form driver: exactly ``read_form`` and ``fill_form``, one visible window at a time.

Each operation checks its URL before anything opens: the shared job-board denylist first (a
board is ``job_board_refused``, named in ``refused_as``, and no window opens), then the
production floor (https on a public DNS name), then the host policy. It takes the one-window
slot without waiting (a second operation gets ``driver_busy`` at once) and runs on its own
non-daemon worker thread, where every Playwright object is created and stays. The page's URL is
checked again, the same way, after it loads and before every value is set, and so is every
main-frame navigation and popup the page started meanwhile: a redirect, a refresh, a script or a
popup heading for a job board stops with ``job_board_refused``, for a known sign-in provider
with ``login_required``, and for any other host with ``host_refused``. This gate is asked before
the page's own actions, so such a navigation is named, not reported ``page_acted``. The
allowlist governs top-level navigation; job-board hosts are also blocked at the network layer,
for the window's whole life (:mod:`companion.driver._watch`), so no child frame, popup or script
reaches one.

After every load, once the page shows a control or a wall marker (or a short wait has passed),
and on a fill again before every value is set, the wall check looks at the page read-only
(:mod:`companion.driver._walls`): a visible CAPTCHA challenge stops with ``captcha``, an
account-creation step with ``account_required``, a login step with ``login_required``. At a wall
a read returns no controls and a fill sets nothing more; a refused or walled window is closed,
never handed over (decision 5 of story 6.2), and the result names what was seen.

Two consequences, stated: an ATS form embedded on an employer's own domain (a careers page with
``?gh_jid=`` or ``?ashby_jid=``) is on a host the allowlist does not name and ends
``host_refused``, so the offer keeps the clipboard path; and a Workday form usually asks for an
account, so it usually ends ``account_required`` or ``login_required``.

A read closes its window when it ends. A page whose form controls or buttons sit in a child
frame is reported ``form_in_frame``; a main frame with no control, after a short wait for a
client-rendered form, is ``no_form``.

While a fill runs, the page is watched passively (``request``, ``framenavigated`` and ``popup``
events; nothing is intercepted but requests to job boards). A request that is not a GET, a
main-frame navigation or a popup stops the fill at once with ``page_acted``, records what
happened (method and host only), and carries the plain notice that the page may have sent the
form. A fill returns as soon as it stops and hands the window to Bruno; the worker keeps the
slot until he closes the window or the companion stops, and says so on stderr when the stop
closes it. A fill whose plan carries a ``fill_ref`` (story 9.6) is recorded in the stop's
:class:`~companion.driver._handovers.Handovers` when its window is handed over, and again when
that window closes, for whatever reason; the companion's ``status`` reports it, in memory only.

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

from playwright.sync_api import Browser, Page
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
from companion.driver._handovers import Handovers
from companion.driver._launch import BrowserChannelError, BrowserLauncher
from companion.driver._policy import HostFloor, HostPolicy, Origin, origin_of, production_floor
from companion.driver._walls import survey_walls, wait_for_content
from companion.driver._watch import Gate, JobBoardBlock, Stop, Watch, is_job_board_url
from propulse.domain.driver import (
    BROWSER_REMEDY,
    CHANNEL_REMEDY,
    MAX_URL_LENGTH,
    PAGE_ACTED_NOTICE,
    DeclinedControl,
    DriverStatus,
    FilledControl,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
    WallMarker,
    request_host,
)
from propulse.domain.form_hosts import is_identity_host
from propulse.domain.job_boards import job_board_of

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

type _Fallback[R] = Callable[[DriverStatus, str | None], R]
type _Job[R] = Callable[[Page], tuple[R, bool]]


class DriverStop:
    """The companion's stop: it closes a handed-over window and waits for the driver.

    It also carries the companion's one memory of the windows handed over (story 9.6),
    :attr:`handovers`, which the driver writes and the ``status`` operation reads.
    """

    def __init__(self, handovers: Handovers | None = None) -> None:
        """Create an unset stop with no worker yet.

        Args:
            handovers: The handed-over windows' memory; a fresh one by default.
        """
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._workers: list[threading.Thread] = []
        self.handovers = Handovers() if handovers is None else handovers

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
    """The page did not load, landed on a refused host or a wall, or the window was closed."""

    def __init__(self, stop: Stop) -> None:
        super().__init__(stop.status.value)
        self.stop = stop

    @classmethod
    def of(cls, status: DriverStatus) -> "_NavigationError":
        """A stop with ``status`` alone."""
        return cls(Stop(status))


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


def _closed_or(page: Page, status: DriverStatus) -> DriverStatus:
    return DriverStatus.WINDOW_CLOSED if page.is_closed() else status


@dataclass(frozen=True)
class _Context:
    """What a job needs besides the page: the URL gate, the deadline, the upload root."""

    gate: Gate
    budget: Budget
    upload_root: Path | None
    block: JobBoardBlock


def _navigate(page: Page, url: str, context: _Context, watch: Watch) -> None:
    """Load ``url``, wait for the load event, and check where the page landed.

    Raises:
        _NavigationError: The load failed (on a job board when its hops headed for one),
            answered an HTTP error, landed on a job board, a sign-in provider or a refused
            host, or the window closed.
    """
    try:
        response = page.goto(url, wait_until="load", timeout=NAVIGATION_TIMEOUT_MS)
    except PlaywrightError as error:
        board = watch.refused(context.gate, boards_only=True)  # blocked on its way to a board
        if board is not None:
            raise _NavigationError(board) from error
        raise _NavigationError.of(_closed_or(page, DriverStatus.NAVIGATION_FAILED)) from error
    stop = context.gate(page.url)
    if stop is not None:
        raise _NavigationError(stop)
    if response is not None and not response.ok:
        raise _NavigationError.of(DriverStatus.NAVIGATION_FAILED)


def _check_walls(page: Page, context: _Context, *, light: bool = False) -> tuple[WallMarker, ...]:
    """Run the wall check; the markers seen when there is no wall (``captcha_on_submit``).

    Raises:
        _NavigationError: The page is a wall, with its status and markers.
    """
    survey = survey_walls(page, context.budget, light=light)
    if survey.status is not None:
        raise _NavigationError(Stop(survey.status, markers=survey.markers))
    return survey.markers


def _stopped_form(host: str, stop: Stop) -> ObservedForm:
    return ObservedForm(
        host=host, status=stop.status, refused_as=stop.refused_as, wall_markers=stop.markers
    )


def _stopped_fill(host: str, stop: Stop) -> FillResult:
    return FillResult(
        host=host, status=stop.status, refused_as=stop.refused_as, wall_markers=stop.markers
    )


def _page_url(page: Page) -> str | None:
    """The URL the controls were read on, when it fits a result (story 6.4)."""
    url = page.url
    return url if len(url) <= MAX_URL_LENGTH else None


def _read(page: Page, url: str, host: str, context: _Context) -> tuple[ObservedForm, bool]:
    """Read the form at ``url``; the window is never handed over after a read."""
    watch = Watch(page, context.block)
    try:
        _navigate(page, url, context, watch)
        wait_for_content(page)
        markers = _check_walls(page, context)
        controls = read_controls(page, context.budget)
        if not controls.controls:
            wait_for_a_control(page)
            markers = _check_walls(page, context)  # a client-rendered step may be a wall
            controls = read_controls(page, context.budget)
        submits = survey_submit_controls(page, context.budget)
        framed = form_in_frame(page)
    except _NavigationError as stopped:
        return _stopped_form(host, stopped.stop), False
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
        wall_markers=markers,
        page_url=_page_url(page),
    )
    return form, False


@dataclass
class _Entries:
    """What a fill set and declined so far, and why it stopped."""

    stop: Stop = field(default_factory=lambda: Stop(DriverStatus.OK))
    filled: list[FilledControl] = field(default_factory=list)
    declined: list[DeclinedControl] = field(default_factory=list)

    def ended(self, stop: Stop | DriverStatus) -> "_Entries":
        self.stop = stop if isinstance(stop, Stop) else Stop(stop)
        return self


def _before_set(page: Page, context: _Context, watch: Watch, *, first: bool) -> Stop | None:
    """Why the next value must not be set, or ``None`` when it may.

    Raises:
        _NavigationError: The page has become a wall (in full before the first value, in the
            light form before each other).
        DeadlineError: The operation's deadline passed.
    """
    context.budget.guard()
    stop = _refused(page, context, watch)  # named before the page's own actions
    if stop is not None:
        return stop
    if watch.actions:
        return Stop(DriverStatus.PAGE_ACTED)
    _check_walls(page, context, light=not first)
    return None


def _refused(page: Page, context: _Context, watch: Watch) -> Stop | None:
    """A refusal of where the page is, or of where it or a popup headed meanwhile."""
    # Where the page headed first: an aborted job-board load leaves an error page behind.
    return watch.refused(context.gate) or context.gate(page.url)


def _set_entries(page: Page, plan: FillPlan, context: _Context, watch: Watch) -> _Entries:
    """Set each entry in turn, stopping at the first sign the fill must not go on."""
    done = _Entries()
    for position, entry in enumerate(plan.entries):
        try:
            stop = _before_set(page, context, watch, first=position == 0)
            if stop is not None:
                return done.ended(stop)
            outcome = fill_entry(page, entry, context.upload_root)
            if isinstance(outcome, FilledControl):
                done.filled.append(outcome)
            else:
                done.declined.append(outcome)
            page.wait_for_timeout(SETTLE_MS)
        except _NavigationError as walled:
            return done.ended(walled.stop)
        except DeadlineError:
            return done.ended(DriverStatus.DEADLINE)
        except WindowClosedError:
            return done.ended(DriverStatus.WINDOW_CLOSED)
        except PlaywrightError:
            return done.ended(_closed_or(page, DriverStatus.FAILED))
    try:
        stop = _refused(page, context, watch)
    except PlaywrightError:
        return done.ended(_closed_or(page, DriverStatus.FAILED))
    if stop is not None:
        return done.ended(stop)
    if watch.actions:
        return done.ended(DriverStatus.PAGE_ACTED)
    return done.ended(_closed_or(page, DriverStatus.OK))


def _fill(page: Page, plan: FillPlan, host: str, context: _Context) -> tuple[FillResult, bool]:
    """Check for a wall, enumerate the submit-like controls, then set each entry, watching."""
    watch = Watch(page, context.block)
    try:
        _navigate(page, plan.url, context, watch)
        watch.arm()
        wait_for_content(page)
        markers = _check_walls(page, context)
        survey = survey_submit_controls(page, context.budget)  # before the first value is set
    except _NavigationError as stopped:
        return _stopped_fill(host, stopped.stop), False
    except DeadlineError:
        return FillResult(host=host, status=DriverStatus.DEADLINE), False
    except PlaywrightError:
        return FillResult(host=host, status=_closed_or(page, DriverStatus.FAILED)), False
    done = _set_entries(page, plan, context, watch)
    stop = done.stop
    result = FillResult(
        host=host,
        status=stop.status,
        filled=tuple(done.filled),
        declined=tuple(done.declined),
        submit_controls=survey.controls,
        submit_controls_truncated=survey.truncated,
        page_actions=tuple(watch.actions),
        notice=PAGE_ACTED_NOTICE if stop.status is DriverStatus.PAGE_ACTED else None,
        refused_as=stop.refused_as,
        wall_markers=stop.markers or markers,
    )
    return result, stop.status in {DriverStatus.OK, DriverStatus.PAGE_ACTED}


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
            policy: Whether a scheme, host and port may be opened; ``EMPLOYER_ATS`` in
                production. The job-board denylist is asked before it, whatever it is.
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

        refused = self._gate(request.url, landing=False)
        if refused is not None:  # a refused URL never launches a browser
            return _stopped_form(host, refused)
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

        refused = self._gate(plan.url, landing=False)
        if refused is not None:  # a refused URL never launches a browser
            return _stopped_fill(host, refused)
        return self._run(
            lambda page, ctx: _fill(page, plan, host, ctx), fallback, (plan.fill_ref, host)
        )

    def _gate(self, url: str, *, landing: bool = True) -> Stop | None:
        """Why ``url`` may not be opened or stayed on, or ``None`` when it may.

        The job-board denylist is asked first, whatever the floor and the policy say; then the
        floor, then the policy. A page that landed on a known sign-in provider is a login wall.
        """
        origin = origin_of(url)
        host = request_host(url) if origin is None else origin.host
        board = job_board_of(host) if host else None
        if board is not None:
            return Stop(DriverStatus.JOB_BOARD_REFUSED, refused_as=board)
        if self._admits(origin):
            return None
        if landing and host and is_identity_host(host):
            return Stop(DriverStatus.LOGIN_REQUIRED, markers=(WallMarker.IDENTITY_PROVIDER,))
        return Stop(DriverStatus.HOST_REFUSED)

    def _admits(self, origin: Origin | None) -> bool:
        try:
            return (
                origin is not None
                and self._floor(origin)
                and self._policy(origin.scheme, origin.host, origin.port)
            )
        except Exception:  # a broken floor or policy refuses: fail closed
            return False

    def _run[R](
        self,
        job: Callable[[Page, _Context], tuple[R, bool]],
        fallback: _Fallback[R],
        handover: tuple[str | None, str] = (None, ""),
    ) -> R:
        """Run ``job`` on a fresh worker thread holding the slot; ``driver_busy`` when taken.

        ``handover`` is the fill's reference and host, recorded when its window is handed over.
        """
        if not self._slot.acquire(blocking=False):
            return fallback(DriverStatus.DRIVER_BUSY, None)
        context = _Context(
            self._gate,
            Budget(self._clock() + self._deadline_seconds, self._clock),
            self._upload_root,
            JobBoardBlock(),
        )
        op: _Op[R] = _Op()
        worker = threading.Thread(
            target=self._work,
            args=(lambda page: job(page, context), fallback, op, context.block, handover),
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

    def _work[R](  # noqa: PLR0913 - the worker's hand-off, one thread argument list
        self,
        job: _Job[R],
        fallback: _Fallback[R],
        op: _Op[R],
        block: JobBoardBlock,
        handover: tuple[str | None, str],
    ) -> None:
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
                self._operate(browser, job, op, block, handover)
        except Exception:  # closing the browser failed: the result, if any, stands
            op.give(fallback(DriverStatus.FAILED, None))
        finally:
            op.give(fallback(DriverStatus.FAILED, None))  # a no-op when a result was given
            self._slot.release()
            op.ready.set()

    def _operate[R](  # noqa: PLR0913 - the worker's hand-off, as ``_work`` received it
        self,
        browser: Browser,
        job: _Job[R],
        op: _Op[R],
        abort_job_board: JobBoardBlock,
        handover: tuple[str | None, str],
    ) -> None:
        context = browser.new_context(accept_downloads=False)
        held = False
        try:
            # The one route: requests to job-board hosts are aborted, for the window's whole life.
            context.route(is_job_board_url, abort_job_board)
            page = context.new_page()
            result, hand_over = job(page)
            waited = op.give(result)
            if hand_over and waited:
                self._stop.handovers.handed_over(*handover)  # in memory only (story 9.6)
                held = True
                op.ready.set()  # the caller has its result; the window is Bruno's now
                self._hold(page, browser)
        finally:
            try:
                context.close()
            finally:
                if held:  # closed by Bruno, the browser or the stop: reported, never acted on
                    self._stop.handovers.closed(handover[0])

    def _hold(self, page: Page, browser: Browser) -> None:
        """Keep the handed-over window until it is closed or the companion stops.

        The wait is Playwright's own, so the job-board route keeps answering while Bruno uses
        the window: a sync handler runs only while the worker is inside a Playwright call.
        """
        while not page.is_closed() and browser.is_connected():
            if self._stop.is_set():
                console.say(HANDED_OVER_CLOSING)
                return
            try:
                page.wait_for_timeout(self._poll_seconds * 1000)
            except PlaywrightError:
                return
