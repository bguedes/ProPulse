"""The one place the browser is launched: visible, sandboxed, on the installed channel.

:func:`visible_launcher` builds the launcher seam the driver takes. Each call of the seam opens
Playwright on the calling thread and launches the installed browser of ``channel`` (``msedge``
or ``chrome``) with the literal ``headless=False`` and ``chromium_sandbox=True``; nothing else in
the driver launches anything, and nothing is ever downloaded. A channel outside that set gives a
launcher that raises :class:`BrowserChannelError`, which the driver answers with
``driver_unavailable`` and the channel remedy.

There is no persistent profile: the driver opens a fresh, non-persistent context per operation.
Playwright keeps a temporary profile directory on disk while the window is open and removes it
when the browser closes.
"""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Final

from playwright.sync_api import Browser, sync_playwright

CHANNELS: Final = frozenset({"msedge", "chrome"})
"""The browser channels the companion accepts: the installed Edge or the installed Chrome."""

type BrowserLauncher = Callable[[], AbstractContextManager[Browser]]
"""Opens a visible browser for one operation, on the calling thread; closes it on exit."""


class BrowserChannelError(LookupError):
    """The configured browser channel is not one of :data:`CHANNELS`."""


@contextmanager
def _visible_browser(channel: str) -> Iterator[Browser]:
    """Launch the installed ``channel`` browser, visible, and close it when the block ends."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel, headless=False, chromium_sandbox=True)
        try:
            yield browser
        finally:
            browser.close()


def visible_launcher(channel: str) -> BrowserLauncher:
    """The launcher seam for ``channel``.

    Args:
        channel: ``msedge`` or ``chrome``: the installed browser to drive.

    Returns:
        A launcher that opens that browser, visible, each time it is called; for any other
        channel, one that raises :class:`BrowserChannelError` and opens nothing.
    """

    def launch() -> AbstractContextManager[Browser]:
        if channel not in CHANNELS:
            raise BrowserChannelError(f"the browser channel must be one of {sorted(CHANNELS)}")
        return _visible_browser(channel)

    return launch
