"""The token-guarded loopback protocol the container calls (AD-29, AD-25).

The server binds ``127.0.0.1`` on an ephemeral port and serves a closed, named set of
operations under ``/ops/<name>``. Every request must carry ``Authorization: Bearer <token>``;
the token is compared in constant time before anything else happens, so an unauthenticated
request never reaches an operation. There is no generic execute or navigate call. This story
ships ``status`` only; ``read_posting``, ``read_form`` and ``fill_form`` arrive with the form
driver.
"""

import hmac
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import MappingProxyType
from typing import Final

LOOPBACK: Final = "127.0.0.1"
OPS_PREFIX: Final = "/ops/"
BEARER_PREFIX: Final = "Bearer "
REQUEST_TIMEOUT_SECONDS: Final = 5.0
_SHUTDOWN_POLL_SECONDS: Final = 0.2

type JsonObject = dict[str, object]


@dataclass(frozen=True)
class Operation:
    """One named operation: the HTTP method it answers and the handler that produces data."""

    method: str
    handler: Callable[[], JsonObject]


def _status() -> JsonObject:
    return {"status": "running"}


OPERATIONS: Final[Mapping[str, Operation]] = MappingProxyType(
    {"status": Operation(method="GET", handler=_status)}
)


def envelope(
    *,
    ok: bool,
    data: JsonObject | None = None,
    error: JsonObject | None = None,
    meta: JsonObject | None = None,
) -> JsonObject:
    """Build the ``{ok, data, error, meta}`` response envelope.

    Args:
        ok: Whether the operation succeeded.
        data: The payload on success, ``None`` on failure.
        error: ``{code, message}`` on failure, ``None`` on success.
        meta: Non-payload detail, such as the operation name.

    Returns:
        The envelope as a JSON-ready dict.
    """
    return {"ok": ok, "data": data, "error": error, "meta": meta or {}}


def _failure(code: str, message: str) -> JsonObject:
    return envelope(ok=False, error={"code": code, "message": message})


def _is_authorized(header: str | None, token: bytes) -> bool:
    if header is None or not header.startswith(BEARER_PREFIX):
        return False
    presented = header.removeprefix(BEARER_PREFIX).encode("utf-8", errors="replace")
    return hmac.compare_digest(presented, token)


def _handler_class(token: str, operations: Mapping[str, Operation]) -> type[BaseHTTPRequestHandler]:
    expected = token.encode("utf-8")

    class _Handler(BaseHTTPRequestHandler):
        server_version = "propulse-companion"
        sys_version = ""
        timeout = REQUEST_TIMEOUT_SECONDS

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            """Stay silent: the companion writes nothing to logs or stderr per request."""

        def _send(self, status: HTTPStatus, body: JsonObject) -> None:
            payload = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            if status is HTTPStatus.UNAUTHORIZED:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
            self.close_connection = True

        def _dispatch(self) -> None:
            if not _is_authorized(self.headers.get("Authorization"), expected):
                self._send(
                    HTTPStatus.UNAUTHORIZED,
                    _failure("unauthorized", "a valid bearer token is required"),
                )
                return
            name = self.path.removeprefix(OPS_PREFIX) if self.path.startswith(OPS_PREFIX) else ""
            operation = operations.get(name)
            if operation is None:
                self._send(HTTPStatus.NOT_FOUND, _failure("unknown_operation", "no such operation"))
                return
            if self.command != operation.method:
                self._send(
                    HTTPStatus.METHOD_NOT_ALLOWED,
                    _failure("method_not_allowed", f"{name} answers {operation.method} only"),
                )
                return
            try:
                data = operation.handler()
            except Exception:  # no detail leaves the companion, and no traceback is printed
                self._send(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    _failure("internal_error", "the operation failed"),
                )
                return
            self._send(HTTPStatus.OK, envelope(ok=True, data=data, meta={"operation": name}))

        def do_GET(self) -> None:  # noqa: N802
            """Answer a GET through the guarded dispatcher."""
            self._dispatch()

        def do_POST(self) -> None:  # noqa: N802
            """Answer a POST through the guarded dispatcher."""
            self._dispatch()

        def do_PUT(self) -> None:  # noqa: N802
            """Answer a PUT through the guarded dispatcher."""
            self._dispatch()

        def do_DELETE(self) -> None:  # noqa: N802
            """Answer a DELETE through the guarded dispatcher."""
            self._dispatch()

        def do_PATCH(self) -> None:  # noqa: N802
            """Answer a PATCH through the guarded dispatcher."""
            self._dispatch()

        def do_HEAD(self) -> None:  # noqa: N802
            """Answer a HEAD through the guarded dispatcher, headers only."""
            self._dispatch()

    return _Handler


class CompanionServer:
    """A loopback, token-guarded ``ThreadingHTTPServer`` running on a background thread."""

    def __init__(self, token: str, operations: Mapping[str, Operation] = OPERATIONS) -> None:
        """Bind ``127.0.0.1`` on an ephemeral port; nothing is served until ``start``.

        Args:
            token: The per-start bearer token every request must carry.
            operations: The closed operation registry; defaults to ``OPERATIONS``.
        """
        self._server = ThreadingHTTPServer((LOOPBACK, 0), _handler_class(token, operations))
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": _SHUTDOWN_POLL_SECONDS},
            name="propulse-companion-protocol",
            daemon=True,
        )

    @property
    def port(self) -> int:
        """The ephemeral port the operating system assigned."""
        return int(self._server.server_address[1])

    def start(self) -> None:
        """Start serving on the background thread."""
        self._thread.start()

    def stop(self) -> None:
        """Stop serving and release the port; safe to call when never started."""
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join()
        self._server.server_close()
