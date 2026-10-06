"""The token-guarded loopback protocol the container calls (AD-29, AD-25).

The server binds ``127.0.0.1`` on an ephemeral port and serves a closed, named set of
operations under ``/ops/<name>``. Every request must carry ``Authorization: Bearer <token>``;
the token is compared in constant time before anything else happens, so an unauthenticated
request never reaches an operation or has its body read. There is no generic execute or
navigate call. The operations are exactly ``status`` (GET) and the form driver's ``read_form``
and ``fill_form`` (POST, story 6.1); ``read_posting`` left with ADR-0010. ``status`` answers a
:class:`~propulse.domain.driver.CompanionStatus`: running, the protocol version, and the windows
fills handed over, each by its reference and state only, open or closed (story 9.6), from the
driver's memory; it gains no operation and writes nothing.

A POST carries one JSON object, at most :data:`MAX_BODY_BYTES` long, validated against its
:mod:`propulse.domain.driver` model before the driver sees it; an invalid body is refused with
``body_invalid`` and an oversized one with ``body_too_large``. No driver detail, page text or
traceback ever leaves in an error.
"""

import hmac
import json
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import MappingProxyType
from typing import Final, Protocol

from pydantic import BaseModel, ValidationError

from propulse.domain.driver import (
    COMPANION_REMEDY,
    PROTOCOL_VERSION,
    CompanionStatus,
    DriverStatus,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedForm,
    request_host,
)

LOOPBACK: Final = "127.0.0.1"
OPS_PREFIX: Final = "/ops/"
BEARER_PREFIX: Final = "Bearer "
REQUEST_TIMEOUT_SECONDS: Final = 5.0
MAX_BODY_BYTES: Final = 1024 * 1024
"""The largest request body read; a longer one is refused unread with ``body_too_large``."""
STATUS: Final = "status"
READ_FORM: Final = "read_form"
FILL_FORM: Final = "fill_form"
_SHUTDOWN_POLL_SECONDS: Final = 0.2

type JsonObject = dict[str, object]


@dataclass(frozen=True)
class Operation:
    """One named operation: the HTTP method it answers and its handler.

    The handler takes the decoded JSON body (an empty object for a GET) and returns the data;
    it raises :class:`BodyInvalid` when the body does not validate.
    """

    method: str
    handler: Callable[[JsonObject], JsonObject]


class BodyInvalid(Exception):  # noqa: N818 - named after the error code it answers
    """The request body is not the JSON object its operation expects."""


class DriverOperations(Protocol):
    """The form driver as the protocol sees it: exactly its two operations."""

    def read_form(self, request: FormRequest) -> ObservedForm:
        """Read the form at ``request.url``."""
        ...

    def fill_form(self, plan: FillPlan) -> FillResult:
        """Fill the form at ``plan.url``."""
        ...


class _Unwired:
    """The driver of the default registry: it answers ``driver_unavailable`` and opens nothing."""

    def read_form(self, request: FormRequest) -> ObservedForm:
        return ObservedForm(
            host=request_host(request.url),
            status=DriverStatus.DRIVER_UNAVAILABLE,
            remedy=COMPANION_REMEDY,
        )

    def fill_form(self, plan: FillPlan) -> FillResult:
        return FillResult(
            host=request_host(plan.url),
            status=DriverStatus.DRIVER_UNAVAILABLE,
            remedy=COMPANION_REMEDY,
        )


type StatusReport = Callable[[], CompanionStatus]


def _running() -> CompanionStatus:
    return CompanionStatus(protocol=PROTOCOL_VERSION)


def _validated[M: BaseModel](model: type[M], body: JsonObject) -> M:
    try:
        return model.model_validate(body)
    except ValidationError:  # the validation message may echo the body: it never leaves
        raise BodyInvalid from None


def operations(
    driver: DriverOperations, report: StatusReport = _running
) -> Mapping[str, Operation]:
    """The closed registry, with the driver's two operations bound to ``driver``.

    Args:
        driver: The form driver that answers ``read_form`` and ``fill_form``.
        report: What ``status`` answers: the driver stop's ``handovers.report`` in the
            companion (story 9.6); running with no window by default.

    Returns:
        A read-only mapping of exactly ``status``, ``read_form`` and ``fill_form``.
    """

    def status(body: JsonObject) -> JsonObject:
        del body
        return report().model_dump(mode="json")

    def read_form(body: JsonObject) -> JsonObject:
        return driver.read_form(_validated(FormRequest, body)).model_dump(mode="json")

    def fill_form(body: JsonObject) -> JsonObject:
        return driver.fill_form(_validated(FillPlan, body)).model_dump(mode="json")

    return MappingProxyType(
        {
            STATUS: Operation(method="GET", handler=status),
            READ_FORM: Operation(method="POST", handler=read_form),
            FILL_FORM: Operation(method="POST", handler=fill_form),
        }
    )


OPERATIONS: Final[Mapping[str, Operation]] = operations(_Unwired())
"""The default registry: its driver operations answer ``driver_unavailable``."""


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


BODY_INVALID: Final = "body_invalid"
BODY_TOO_LARGE: Final = "body_too_large"
_BODY_MESSAGES: Final = {
    BODY_INVALID: "the request body is not the JSON object this operation takes",
    BODY_TOO_LARGE: f"the request body is longer than {MAX_BODY_BYTES} bytes",
}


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
            body = self._body() if operation.method == "POST" else {}
            if isinstance(body, HTTPStatus):
                too_large = body is HTTPStatus.REQUEST_ENTITY_TOO_LARGE
                code = BODY_TOO_LARGE if too_large else BODY_INVALID
                self._send(body, _failure(code, _BODY_MESSAGES[code]))
                return
            try:
                data = operation.handler(body)
            except BodyInvalid:
                self._send(
                    HTTPStatus.BAD_REQUEST, _failure(BODY_INVALID, _BODY_MESSAGES[BODY_INVALID])
                )
                return
            except Exception:  # no detail leaves the companion, and no traceback is printed
                self._send(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    _failure("internal_error", "the operation failed"),
                )
                return
            self._send(HTTPStatus.OK, envelope(ok=True, data=data, meta={"operation": name}))

        def _body(self) -> JsonObject | HTTPStatus:
            """The request's JSON object, or the status refusing it; read only after the token."""
            length = self.headers.get("Content-Length")
            if length is None or not (length.isascii() and length.strip().isdigit()):
                return HTTPStatus.BAD_REQUEST
            size = int(length)
            if size > MAX_BODY_BYTES:
                return HTTPStatus.REQUEST_ENTITY_TOO_LARGE
            try:
                decoded = json.loads(self.rfile.read(size))
            except (OSError, ValueError):
                return HTTPStatus.BAD_REQUEST
            return decoded if isinstance(decoded, dict) else HTTPStatus.BAD_REQUEST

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
