"""The state-changing routes' guard: a client header, and no request from another site.

A route names the ``X-ProPulse-Client`` values it accepts (``app``, the frontend; ``cli``, the
command line). A request without one of them, or whose ``Sec-Fetch-Site`` is present and not
``same-origin``, is refused with 403 ``forbidden`` in the envelope: another site can neither
send the header without a preflight nor hide that it is cross-site. A client that sends no
``Sec-Fetch-Site`` (the CLI) is accepted.
"""

from collections.abc import Collection
from typing import Final

from fastapi import Request
from fastapi.responses import JSONResponse

from propulse.api.cv import CLIENT_HEADER, HTTP_FORBIDDEN, NO_STORE
from propulse.api.envelope import envelope

FORBIDDEN: Final = "forbidden"
FETCH_SITE_HEADER: Final = "Sec-Fetch-Site"
SAME_ORIGIN: Final = "same-origin"
CROSS_SITE_MESSAGE: Final = "this route is used only from ProPulse's own page or its command line"


def client_message(allowed: Collection[str]) -> str:
    """``this route requires the header X-ProPulse-Client: app or cli``."""
    return f"this route requires the header {CLIENT_HEADER}: {' or '.join(sorted(allowed))}"


def forbidden(message: str) -> JSONResponse:
    """The 403 envelope."""
    body = envelope(ok=False, error={"code": FORBIDDEN, "message": message})
    return JSONResponse(body, status_code=HTTP_FORBIDDEN, headers=NO_STORE)


def refused(
    request: Request,
    allowed: Collection[str],
    *,
    header_message: str | None = None,
    site_message: str = CROSS_SITE_MESSAGE,
) -> JSONResponse | None:
    """The 403 refusal of ``request``, or ``None`` when it may proceed.

    Args:
        request: The request.
        allowed: The accepted ``X-ProPulse-Client`` values.
        header_message: The message of a missing or unknown header; by default it names
            ``allowed``.
        site_message: The message of a cross-site request.
    """
    if request.headers.get(CLIENT_HEADER) not in allowed:
        return forbidden(header_message or client_message(allowed))
    site = request.headers.get(FETCH_SITE_HEADER)
    if site is not None and site != SAME_ORIGIN:
        return forbidden(site_message)
    return None
