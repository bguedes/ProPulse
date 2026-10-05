"""A loopback fixture server for the form driver's tests, and the test-only host policy.

:class:`FixtureServer` serves ``tests/fixtures/forms/*.html`` from a stdlib
``ThreadingHTTPServer`` on ``127.0.0.1:0`` and counts every request to its two sentinels:
``/submitted`` (each fixture form's ``action``, and its one link) and ``/submit-event`` (the
beacon a page's ``submit`` listener would send). The driver's tests assert both stay at zero,
except where a page's own ``addEventListener`` script submits, which the driver can only detect
after the fact. ``/redirect-away`` sends the browser to the same server under ``localhost``;
``/apply-then-login`` sends it to ``/careers/login``, which serves ``login_path.html`` on a
login path (story 6.2).

:func:`admit_loopback` is the host policy the tests inject: it admits only the fixture server's
host. It lives here, under ``tests/``, and nowhere in ``companion/`` (story 6.1, decision 4).
"""

import threading
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Final

FORMS: Final = Path(__file__).resolve().parent
LOOPBACK: Final = "127.0.0.1"
SUBMITTED: Final = "/submitted"
SUBMIT_EVENT: Final = "/submit-event"
SENTINELS: Final = (SUBMITTED, SUBMIT_EVENT)
REDIRECT_AWAY: Final = "/redirect-away"
"""Redirects to the same server under ``localhost``: another host, which the policy refuses."""
REDIRECT_TO_LOGIN: Final = "/apply-then-login"
"""Redirects to :data:`LOGIN_PATH`, on the same host."""
LOGIN_PATH: Final = "/careers/login"
"""Serves ``login_path.html``: a page on a login path, with no password field."""


def admit_loopback(scheme: str, host: str, port: int | None) -> bool:
    """The test-only host policy: the loopback fixture server over http, and nothing else."""
    return scheme == "http" and host == LOOPBACK


def no_floor(origin: object) -> bool:
    """The test-only floor seam: the fixture server is plain http on loopback, which the
    production floor refuses by design."""
    return True


class FixtureServer:
    """The fixture forms on loopback, with a count of every sentinel request."""

    def __init__(self) -> None:
        self.hits: Counter[str] = Counter()
        self._lock = threading.Lock()
        handler = self._handler_class()
        self._server = ThreadingHTTPServer((LOOPBACK, 0), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://{LOOPBACK}:{self._server.server_address[1]}"

    def url(self, name: str) -> str:
        return f"{self.base}/{name}"

    def sentinel_hits(self) -> int:
        with self._lock:
            return sum(self.hits[path] for path in SENTINELS)

    def _count(self, path: str) -> None:
        with self._lock:
            self.hits[path] += 1

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        server = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                """Stay silent."""

            def _answer(self) -> None:
                path = self.path.split("?", 1)[0]
                if path in SENTINELS:
                    server._count(path)
                    self._send(HTTPStatus.OK, b"submitted", "text/plain")
                    return
                if path == REDIRECT_AWAY:
                    port = server._server.server_address[1]
                    self._redirect(f"http://localhost:{port}/application.html")
                    return
                if path == REDIRECT_TO_LOGIN:
                    self._redirect(LOGIN_PATH)
                    return
                if path == LOGIN_PATH:
                    page = FORMS / "login_path.html"
                    self._send(HTTPStatus.OK, page.read_bytes(), "text/html; charset=utf-8")
                    return
                page = FORMS / path.lstrip("/")
                if path.endswith(".html") and page.parent == FORMS and page.is_file():
                    self._send(HTTPStatus.OK, page.read_bytes(), "text/html; charset=utf-8")
                    return
                self._send(HTTPStatus.NOT_FOUND, b"not found", "text/plain")

            def _redirect(self, location: str) -> None:
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _send(self, status: HTTPStatus, body: bytes, kind: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                self._answer()

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                self._answer()

        return _Handler

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@contextmanager
def fixture_server() -> Iterator[FixtureServer]:
    """A started fixture server, stopped when the block ends."""
    server = FixtureServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()
