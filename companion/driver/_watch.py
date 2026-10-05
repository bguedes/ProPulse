"""What the page does by itself, watched passively, and the one network block: job boards.

:class:`Watch` listens to the page's ``framenavigated`` and ``popup`` events and to the
``request`` events of its whole browser context, so a popup's first navigation is seen even
before its ``popup`` event; nothing is intercepted. Once armed (a fill, after the load), a
request that is not a GET, a main-frame navigation or a popup is a page action, and every
main-frame navigation request, of the page or of a popup, is kept so the driver can ask its URL
gate about it before the next value is set: a page that heads for a job board or a sign-in
provider stops with that named status, not ``page_acted``, and a popup to a refused host is
closed.

The allowlist governs top-level navigation. Job-board hosts are also blocked at the network
layer: :func:`is_job_board_url` and a :class:`JobBoardBlock` are the one ``route`` the
driver installs, on the whole browser context, for the window's whole life (a handed-over
window included). It aborts every request to a host the shared job-board denylist names,
LinkedIn first, so a child frame, a popup or a script can never reach one; it never touches a
request to any other host, whatever its method (story 6.2, ADR-0008's amendment of 2026-10-05).
A blocked main-frame navigation, of the page or of a popup, is remembered, so the fill names the
board even when the browser never reported the request (a popup's first navigation) or left an
error page behind; a blocked subresource (a script, an image, a child frame) is only aborted.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Frame, Page, Request, Route

from propulse.domain.driver import (
    DriverStatus,
    PageAction,
    PageActionKind,
    WallMarker,
    request_host,
)
from propulse.domain.job_boards import job_board_of

WEB_SCHEMES: Final = ("http://", "https://")
BLOCKED_BY_CLIENT: Final = "blockedbyclient"


@dataclass(frozen=True)
class Stop:
    """Why an operation stops before or instead of its work: a status, a board, the markers."""

    status: DriverStatus
    refused_as: str | None = None
    markers: tuple[WallMarker, ...] = ()


type Gate = Callable[[str], Stop | None]
"""Why the driver may not open or stay on a URL, or ``None`` when it may."""


def is_job_board_url(url: str) -> bool:
    """Whether ``url`` is on a host the shared job-board denylist names."""
    host = request_host(url)
    return bool(host) and job_board_of(host) is not None


class JobBoardBlock:
    """The route handler: abort a request to a job board, and remember a blocked navigation."""

    def __init__(self) -> None:
        """Start with nothing blocked."""
        self.navigations: list[str] = []

    def __call__(self, blocked: Route) -> None:
        """Abort ``blocked`` before it leaves the browser; never continue or fulfil it."""
        if _main_navigation(blocked.request):
            self.navigations.append(blocked.request.url)
        blocked.abort(BLOCKED_BY_CLIENT)


def _main_navigation(request: Request) -> bool:
    """Whether ``request`` navigates a page's main frame (a page's or a popup's)."""
    try:
        if not request.is_navigation_request():
            return False
    except PlaywrightError:
        return False
    try:
        return request.frame.parent_frame is None
    except PlaywrightError:  # a popup's first navigation, issued before its frame exists
        return True


class Watch:
    """Passive observation of the page, its navigations and its popups."""

    def __init__(self, page: Page, block: JobBoardBlock) -> None:
        """Start listening; nothing counts as a page action until :meth:`arm`."""
        self.block = block
        self.armed = False
        self.actions: list[PageAction] = []
        self.navigations: list[str] = []
        self.popups: list[Page] = []
        page.context.on("request", self._request)  # every page of the context: popups too
        page.on("framenavigated", self._navigated)
        page.on("popup", self._popup)

    def arm(self) -> None:
        """From now on, what the page does by itself is recorded; the load's own hops are not."""
        self.armed = True
        self.navigations = []

    def _record(self, kind: PageActionKind, url: str, method: str | None = None) -> None:
        if self.armed:
            self.actions.append(PageAction(kind=kind, method=method, host=request_host(url)))

    def _request(self, request: Request) -> None:
        if _main_navigation(request):
            self.navigations.append(request.url)
        if request.method != "GET":
            self._record(PageActionKind.REQUEST, request.url, request.method)

    def _navigated(self, frame: Frame) -> None:
        if frame.parent_frame is None:
            self._record(PageActionKind.NAVIGATION, frame.url)

    def _popup(self, popup: Page) -> None:
        self._record(PageActionKind.POPUP, popup.url)
        self.popups.append(popup)

    def refused(self, gate: Gate, *, boards_only: bool = False) -> Stop | None:
        """The first refusal among the navigations and popups seen; refused popups are closed.

        Args:
            gate: The driver's URL gate.
            boards_only: Only a job board counts (a load that failed on its way to one).
        """
        urls = [
            *self.block.navigations,
            *self.navigations,
            *(popup.url for popup in self.popups),
        ]
        for url in urls:
            if not url.lower().startswith(WEB_SCHEMES):
                continue  # a popup not yet navigated, or an error page
            stop = gate(url)
            if stop is None or (boards_only and stop.status is not DriverStatus.JOB_BOARD_REFUSED):
                continue
            self._close_popups()
            return stop
        return None

    def _close_popups(self) -> None:
        for popup in self.popups:
            try:
                popup.close()
            except PlaywrightError:
                continue
