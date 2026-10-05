"""After ``start``, open the app in the user's own browser, once, as soon as it answers (story 9.1).

The companion asks the app's loopback URL (``APP_URL``) for :data:`READY_PATH` until ProPulse
answers, then opens ``APP_URL`` in the default browser, once per start. ProPulse answers when
the reply is its ``/api/gate`` JSON envelope (an object with an ``ok`` key), whatever the HTTP
status; any other reply is another server's. The ask never goes through a proxy: it is a
loopback request, made with an opener that has no proxy handler.

A server that already answers on that address before Compose starts is reported and not
opened: the browser would show whatever it is, not this start's app. Nothing else is ever
opened: not a listing, not an employer page, not a form. ``--no-browser`` or
``PROPULSE_NO_BROWSER=1`` (in the shell or in the project's ``.env``) skips it. A console
browser (lynx, w3m and the like), which would take over the companion's terminal, is never
used; a browser that cannot be opened, or an opener or probe that fails, is not an error: the
URL is printed instead. This is a local launch, not a destination and not a protocol operation
(AD-5, AD-29 as amended 2026-10-05).

The probe and the opener are injected, so no test reaches the network or opens a browser.
"""

import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from typing import Final, Literal

from companion import console

NO_BROWSER_VAR: Final = "PROPULSE_NO_BROWSER"
NO_BROWSER_FLAG: Final = "--no-browser"
READY_PATH: Final = "/api/gate"
"""Answered by ProPulse whenever its server is up, whatever its gate says; unguarded."""
PROBE_TIMEOUT_SECONDS: Final = 2.0
MAX_ANSWER_BYTES: Final = 1_000_000
POLL_SECONDS: Final = 1.0
WAIT_SECONDS: Final = 900.0
"""How long the companion waits for the first answer: the first start builds the image."""
CONSOLE_BROWSERS: Final = frozenset({"lynx", "w3m", "links", "www-browser", "elinks"})
"""Text-mode browsers, which would take over the companion's terminal: never opened."""
TRUE_VALUES: Final = frozenset({"1", "true", "yes", "on"})
OTHER_SERVER: Final = "un autre serveur répond déjà sur 8000"

type Answer = Literal["down", "propulse", "other"]
"""Nothing answered; ProPulse's gate envelope answered; another server answered."""
type Probe = Callable[[str], Answer]
type Opener = Callable[[str], bool]
"""Opens the URL in the default browser; returns whether a browser reported doing so."""


def loopback_opener() -> urllib.request.OpenerDirector:
    """An opener with no proxy, whatever ``HTTP_PROXY`` says: the app is on this machine.

    An empty ``ProxyHandler`` replaces the default one, which would read the proxy variables.
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_LOOPBACK: Final = loopback_opener()


def _is_gate_envelope(body: bytes) -> bool:
    try:
        parsed = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return False
    return isinstance(parsed, dict) and "ok" in parsed


def app_answers(url: str, timeout: float = PROBE_TIMEOUT_SECONDS) -> Answer:
    """Who answers a GET of ``url``, asked without any proxy.

    Args:
        url: The loopback URL of ProPulse's gate report.
        timeout: Seconds before the attempt is given up.

    Returns:
        ``propulse`` for its JSON envelope (whatever the status), ``other`` for any other
        reply, ``down`` when nothing answered.
    """
    try:
        with _LOOPBACK.open(url, timeout=timeout) as response:
            body = response.read(MAX_ANSWER_BYTES)
    except urllib.error.HTTPError as error:  # an error status still carries its body
        body = error.read(MAX_ANSWER_BYTES)
    except (OSError, http.client.HTTPException, ValueError):
        return "down"  # refused, reset or timed out: not up yet
    return "propulse" if _is_gate_envelope(body) else "other"


def default_opener(url: str) -> bool:
    """Open ``url`` in the default graphical browser; a console browser is never used.

    Returns:
        Whether a browser reported opening it; False for a console browser or none at all.
    """
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return False
    name = os.path.basename(str(getattr(browser, "name", ""))).lower()
    if name in CONSOLE_BROWSERS:
        return False
    return bool(browser.open(url, new=2))


def browser_skipped(setting: str | None, *, no_browser: bool) -> bool:
    """Whether the opening is skipped: ``--no-browser``, or ``PROPULSE_NO_BROWSER`` set true."""
    return no_browser or (setting or "").strip().lower() in TRUE_VALUES


def open_app(url: str, opener: Opener) -> bool:
    """Open ``url`` with ``opener``; on any failure, print the URL instead.

    Returns:
        Whether a browser reported opening it. A failure is never an error.
    """
    try:
        opened = opener(url) is True
    except Exception:  # noqa: BLE001 - any opener failure falls back to the printed URL
        opened = False
    if opened:
        console.say(f"propulse companion: opened {url} in your browser")
    else:
        console.say(f"propulse companion: no browser could show the app; open {url}")
    return opened


class AppOpening:
    """Waits in the background for ProPulse to answer, then opens it once, never after stop."""

    def __init__(
        self,
        url: str,
        *,
        probe: Probe = app_answers,
        opener: Opener = default_opener,
        poll_seconds: float = POLL_SECONDS,
        wait_seconds: float = WAIT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wire the wait.

        Args:
            url: The app's loopback URL, the one page ever opened.
            probe: Says who answers a URL.
            opener: Opens the URL in the default browser.
            poll_seconds: The pause between two asks.
            wait_seconds: How long to wait for the first answer before giving up quietly.
            clock: A monotonic clock, in seconds.
        """
        self._url = url
        self._ready = url.rstrip("/") + READY_PATH
        self._probe = probe
        self._opener = opener
        self._poll = poll_seconds
        self._wait = wait_seconds
        self._clock = clock
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._stopped = False
        self._thread: threading.Thread | None = None
        self.opened = 0

    def start(self) -> bool:
        """Check that nothing answers yet, then start waiting in a daemon thread.

        Returns:
            False, with a line on stderr, when a server already answers on the app's address:
            nothing will be opened.
        """
        if self._ask() != "down":
            console.say(f"propulse companion: {OTHER_SERVER} ({self._url}); nothing is opened")
            return False
        self._thread = threading.Thread(target=self._run, name="propulse-app-opener", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop waiting; nothing is opened after this returns. Waits for the thread to end."""
        with self._lock:  # an open in progress finishes first; none starts after
            self._stopped = True
            self._wake.set()
        if self._thread is not None:
            self._thread.join()

    def _ask(self) -> Answer | None:
        """The probe's answer; ``None`` when it raised, the URL then printed."""
        try:
            return self._probe(self._ready)
        except Exception:  # noqa: BLE001 - a failing probe never fails the start
            console.say(f"propulse companion: the app could not be asked; open {self._url}")
            return None

    def _run(self) -> None:
        deadline = self._clock() + self._wait
        while not self._wake.is_set():
            answer = self._ask()
            if answer is None:
                return
            if answer == "propulse":
                self._open_once()
                return
            if self._clock() >= deadline:
                console.say(f"propulse companion: the app has not answered yet; open {self._url}")
                return
            self._wake.wait(self._poll)

    def _open_once(self) -> None:
        with self._lock:
            if self._stopped:
                return
            self.opened += 1
            open_app(self._url, self._opener)
