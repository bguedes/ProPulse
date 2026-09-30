"""The local inference probe: is Ollama or LM Studio answering on the host?

One ``GET`` per listing path, on the base URL's scheme, host and port only (any path in the base
URL is ignored, so ``http://host:1234/v1`` works). The paths depend on the server: Ollama answers
on ``/api/tags`` or its OpenAI-compatible ``/v1/models`` (``OLLAMA_PROBE_PATHS``), LM Studio on
``/v1/models`` (``LMSTUDIO_PROBE_PATHS``). The first ``200`` wins. The whole probe shares one
deadline, ``PROBE_TIMEOUT_SECONDS``: each request gets only what is left of it, and reading a
listing stops once it is spent, so a server that drips its body cannot hold the gate. It calls only
the base URL it is given: the local inference servers of AD-5 (``OLLAMA_BASE_URL``,
``LMSTUDIO_BASE_URL``).

When models are required, the answering listing is read (at most ``MAX_LISTING_BYTES``) and
each required model must appear in it: LM Studio's and the OpenAI-compatible ``/v1/models``
list ``data[].id``, Ollama's ``/api/tags`` lists ``models[].name`` (a model named without a
tag matches its ``:latest``). Presence only: LM Studio loads a downloaded model on its first
request. Without required models the body is never read.
"""

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import httpx

PROBE_TIMEOUT_SECONDS: Final = 2.0
OLLAMA_PROBE_PATHS: Final = ("/api/tags", "/v1/models")
LMSTUDIO_PROBE_PATHS: Final = ("/v1/models",)
HTTP_OK: Final = 200
HTTP_SCHEMES: Final = frozenset({"http", "https"})
MAX_LISTING_BYTES: Final = 1024 * 1024
LISTING_FIELDS: Final[Mapping[str, tuple[str, str]]] = {
    "/v1/models": ("data", "id"),
    "/api/tags": ("models", "name"),
}
"""Per listing path: the array of models, then the field that names each."""
DEFAULT_TAG: Final = ":latest"


@dataclass(frozen=True)
class ProbeResult:
    """What one local server answered.

    Attributes:
        answered: A listing path returned 200 before the deadline.
        missing: The required models its listing does not name, in the order asked.
        unreadable: It answered, but its listing could not be read, so no model is confirmed.
    """

    answered: bool
    missing: tuple[str, ...] = ()
    unreadable: bool = False

    @property
    def ready(self) -> bool:
        """The server answered and lists every required model."""
        return self.answered and not self.unreadable and not self.missing


NOT_ANSWERING: Final = ProbeResult(answered=False)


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
    models: Sequence[str] = (),
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> ProbeResult:
    """Report whether a local inference server answers at ``base_url`` and lists ``models``.

    Args:
        base_url: The server's base URL, for example ``http://host.docker.internal:11434``.
        paths: The listing paths tried in order: ``OLLAMA_PROBE_PATHS`` or
            ``LMSTUDIO_PROBE_PATHS``.
        models: The models the server must list; none by default, and then the body of the
            answering listing is never read.
        timeout: The deadline for the whole probe, every path together, in seconds.
        transport: The transport; the network by default, a mock in tests.
        clock: A monotonic clock, in seconds; for tests.

    Returns:
        ``answered`` when any listing path returns 200 before the deadline, with the required
        models that listing does not name, or ``unreadable`` when it cannot be parsed;
        :data:`NOT_ANSWERING` on any other status, a refused or timed-out connection, an
        unusable URL or a spent deadline. It never raises.
    """
    origin = probe_origin(base_url)
    if origin is None:
        return NOT_ANSWERING
    deadline = clock() + timeout
    try:
        with httpx.Client(
            transport=transport,
            follow_redirects=False,
            trust_env=False,  # no proxy or .netrc from the environment: only the local server
        ) as client:
            for path in paths:
                remaining = deadline - clock()
                if remaining <= 0:
                    return NOT_ANSWERING
                try:
                    url = origin.copy_with(path=path)
                    with client.stream("GET", url, timeout=remaining) as response:
                        if response.status_code == HTTP_OK:
                            return _check_listing(response, path, models, (deadline, clock))
                except httpx.HTTPError:
                    continue
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return NOT_ANSWERING
    return NOT_ANSWERING


def _check_listing(
    response: httpx.Response,
    path: str,
    models: Sequence[str],
    deadline: tuple[float, Callable[[], float]],
) -> ProbeResult:
    """The answer of a listing that returned 200: which of ``models`` it does not name.

    Args:
        response: The listing's streamed response.
        path: The listing path, which names the listing's shape.
        models: The models it must name.
        deadline: The probe's deadline and the clock it is read on.

    Raises:
        httpx.HTTPError: The body could not be read before the deadline; the caller tries the
            next path.
    """
    if not models:
        return ProbeResult(answered=True)
    listed = _listed(_read_capped(response, *deadline), path)
    if listed is None:
        return ProbeResult(answered=True, unreadable=True)
    missing = tuple(model for model in models if not _is_listed(model, listed))
    return ProbeResult(answered=True, missing=missing)


def _read_capped(
    response: httpx.Response, deadline: float, clock: Callable[[], float]
) -> bytes | None:
    """The body, or ``None`` past :data:`MAX_LISTING_BYTES`.

    Raises:
        httpx.ReadTimeout: The deadline passed before the whole body arrived.
    """
    body = bytearray()
    for chunk in response.iter_bytes():
        if clock() >= deadline:
            raise httpx.ReadTimeout("the probe's deadline passed while reading the listing")
        body.extend(chunk)
        if len(body) > MAX_LISTING_BYTES:
            return None
    return bytes(body)


def _listed(body: bytes | None, path: str) -> frozenset[str] | None:
    """The model names of a listing body; ``None`` when it is not the expected shape."""
    fields = LISTING_FIELDS.get(path)
    if body is None or fields is None:
        return None
    try:
        document = json.loads(body)
    except ValueError:  # not JSON, or not UTF-8
        return None
    array, name = fields
    entries = document.get(array) if isinstance(document, dict) else None
    if not isinstance(entries, list):
        return None
    names = [entry.get(name) if isinstance(entry, dict) else None for entry in entries]
    if not all(isinstance(value, str) for value in names):
        return None
    return frozenset(str(value) for value in names)


def _is_listed(model: str, listed: frozenset[str]) -> bool:
    """Whether ``listed`` names ``model``; an untagged Ollama name matches its ``:latest``."""
    return model in listed or (":" not in model and f"{model}{DEFAULT_TAG}" in listed)
