"""The local inference probe: is Ollama or LM Studio answering on the host?

One ``GET`` per listing path, on the base URL's scheme, host and port only (any path in the base
URL is ignored, so ``http://host:1234/v1`` works). The paths depend on the server: Ollama answers
on ``/api/tags`` or its OpenAI-compatible ``/v1/models`` (``OLLAMA_PROBE_PATHS``), LM Studio on
``/v1/models`` (``LMSTUDIO_PROBE_PATHS``). The first ``200`` wins. The whole probe shares one
deadline, ``PROBE_TIMEOUT_SECONDS``: each request gets only what is left of it, and the response
body is never read. It calls only the base URL it is given: the local inference servers of
AD-5 (``OLLAMA_BASE_URL``, ``LMSTUDIO_BASE_URL``).
"""

import time
from collections.abc import Callable, Sequence
from typing import Final

import httpx

PROBE_TIMEOUT_SECONDS: Final = 2.0
OLLAMA_PROBE_PATHS: Final = ("/api/tags", "/v1/models")
LMSTUDIO_PROBE_PATHS: Final = ("/v1/models",)
HTTP_OK: Final = 200
HTTP_SCHEMES: Final = frozenset({"http", "https"})


def probe_origin(base_url: str) -> httpx.URL | None:
    """Reduce ``base_url`` to its scheme, host and port; ``None`` when it is not usable."""
    try:
        parsed = httpx.URL(base_url.strip())
    except (httpx.InvalidURL, ValueError, TypeError):
        return None
    if parsed.scheme not in HTTP_SCHEMES or not parsed.host:
        return None
    return httpx.URL(scheme=parsed.scheme, host=parsed.host, port=parsed.port)


def probe_inference(
    base_url: str,
    paths: Sequence[str],
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Report whether a local inference server answers at ``base_url``.

    Args:
        base_url: The server's base URL, for example ``http://host.docker.internal:11434``.
        paths: The listing paths tried in order: ``OLLAMA_PROBE_PATHS`` or
            ``LMSTUDIO_PROBE_PATHS``.
        timeout: The deadline for the whole probe, every path together, in seconds.
        transport: The transport; the network by default, a mock in tests.
        clock: A monotonic clock, in seconds; for tests.

    Returns:
        ``True`` when any listing path returns 200 before the deadline; ``False`` on any
        other status, a refused or timed-out connection, an unusable URL or a spent deadline.
        It never raises.
    """
    origin = probe_origin(base_url)
    if origin is None:
        return False
    deadline = clock() + timeout
    try:
        with httpx.Client(transport=transport, follow_redirects=False) as client:
            for path in paths:
                remaining = deadline - clock()
                if remaining <= 0:
                    return False
                try:
                    url = origin.copy_with(path=path)
                    with client.stream("GET", url, timeout=remaining) as response:
                        if response.status_code == HTTP_OK:
                            return True
                except httpx.HTTPError:
                    continue
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return False
    return False
