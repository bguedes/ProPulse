"""The HTTP server: uvicorn on ``0.0.0.0:8000`` inside the container.

The host side stays on ``127.0.0.1`` through the Compose port mapping (AD-25), so nothing off
the machine can reach the app. uvicorn handles SIGTERM and SIGINT and returns after a graceful
shutdown. A startup failure (the port is taken, typically) raises :class:`ServerStartError`
instead of uvicorn's own ``sys.exit(3)``, which would collide with "store unusable".
"""

from typing import Final

import uvicorn
from fastapi import FastAPI

HOST: Final = "0.0.0.0"  # the container's interface; Compose publishes it on loopback only
PORT: Final = 8000
APP_URL: Final = f"http://127.0.0.1:{PORT}"


class ServerStartError(Exception):
    """uvicorn could not start serving; nothing was served."""


def serve(app: FastAPI) -> None:
    """Serve ``app`` until shutdown.

    Args:
        app: The application to serve.

    Raises:
        ServerStartError: uvicorn failed to start, for example because the port is taken.
    """
    # No access log: stdout carries only the emitter's JSON lines.
    config = uvicorn.Config(app, host=HOST, port=PORT, server_header=False, access_log=False)
    server = uvicorn.Server(config)
    try:
        server.run()
    except SystemExit as exit_:  # uvicorn exits on a bind failure
        raise ServerStartError(f"uvicorn exited with {exit_.code}") from None
    if not server.started:
        raise ServerStartError("uvicorn did not start")
