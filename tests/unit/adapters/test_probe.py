"""The local inference probe: Ollama's path, then LM Studio's; never the network in tests."""

from collections.abc import Callable, Iterator

import httpx
import pytest

from propulse.adapters.llm.probe import (
    LMSTUDIO_PROBE_PATHS,
    OLLAMA_PROBE_PATHS,
    PROBE_TIMEOUT_SECONDS,
    probe_inference,
)

BASE = "http://host.docker.internal:11434"


def _transport(
    statuses: dict[str, int] | None = None, error: Exception | None = None
) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if error is not None:
            raise error
        return httpx.Response((statuses or {}).get(request.url.path, 404))

    return httpx.MockTransport(handle), seen


def test_the_paths_and_the_timeout_are_named() -> None:
    assert OLLAMA_PROBE_PATHS == ("/api/tags", "/v1/models")
    assert PROBE_TIMEOUT_SECONDS == 2.0


def test_ollama_answering_passes_after_one_request() -> None:
    transport, seen = _transport({"/api/tags": 200})

    assert probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=transport)

    assert [str(request.url) for request in seen] == [f"{BASE}/api/tags"]
    assert all(request.method == "GET" for request in seen)


def test_the_lm_studio_paths_try_only_its_listing() -> None:
    transport, seen = _transport({"/api/tags": 200, "/v1/models": 200})

    assert LMSTUDIO_PROBE_PATHS == ("/v1/models",)
    assert probe_inference(f"{BASE}/v1", LMSTUDIO_PROBE_PATHS, transport=transport)

    assert [request.url.path for request in seen] == ["/v1/models"]


def test_the_lm_studio_paths_fail_when_only_ollamas_listing_answers() -> None:
    transport, seen = _transport({"/api/tags": 200})

    assert not probe_inference(BASE, LMSTUDIO_PROBE_PATHS, transport=transport)

    assert [request.url.path for request in seen] == ["/v1/models"]


def test_lm_studio_only_passes() -> None:
    transport, seen = _transport({"/api/tags": 404, "/v1/models": 200})

    assert probe_inference(f"{BASE}/", OLLAMA_PROBE_PATHS, transport=transport)

    assert [request.url.path for request in seen] == ["/api/tags", "/v1/models"]


@pytest.mark.parametrize("status", [404, 500, 301])
def test_any_other_status_fails(status: int) -> None:
    transport, seen = _transport({"/api/tags": status, "/v1/models": status})

    assert not probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=transport)
    assert len(seen) == 2


@pytest.mark.parametrize(
    "make_error",
    [
        lambda request: httpx.ConnectError("refused", request=request),
        lambda request: httpx.ReadTimeout("timed out", request=request),
        lambda request: httpx.ConnectTimeout("timed out", request=request),
    ],
    ids=["refused", "read-timeout", "connect-timeout"],
)
def test_refused_or_timed_out_fails(make_error: Callable[[httpx.Request], Exception]) -> None:
    error = make_error(httpx.Request("GET", BASE))
    transport, seen = _transport(error=error)

    assert not probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=transport)
    assert len(seen) == 2


@pytest.mark.parametrize("url", ["", "not a url", "ftp://host:1", "http://"])
def test_an_unusable_url_fails_without_raising(url: str) -> None:
    transport, _ = _transport({"/api/tags": 200})

    assert not probe_inference(url, OLLAMA_PROBE_PATHS, transport=transport)


class FakeClock:
    def __init__(self) -> None:
        self.now = 50.0

    def __call__(self) -> float:
        return self.now


def test_each_request_gets_only_what_is_left_of_one_deadline() -> None:
    clock = FakeClock()
    timeouts: list[dict[str, float | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        clock.now += 1.5  # the first path eats most of the budget
        return httpx.Response(404)

    transport = httpx.MockTransport(handle)
    assert not probe_inference(
        BASE, OLLAMA_PROBE_PATHS, timeout=2.0, transport=transport, clock=clock
    )

    assert [timeout["read"] for timeout in timeouts] == [2.0, 0.5]


def test_a_spent_deadline_skips_the_second_path() -> None:
    clock = FakeClock()
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        clock.now += 2.0
        return httpx.Response(404)

    transport = httpx.MockTransport(handle)
    assert not probe_inference(
        BASE, OLLAMA_PROBE_PATHS, timeout=2.0, transport=transport, clock=clock
    )

    assert seen == ["/api/tags"]


@pytest.mark.parametrize(
    "url",
    ["http://host.docker.internal:1234/v1", "http://host.docker.internal:1234/v1/?x=1#frag"],
)
def test_a_path_in_the_base_url_is_ignored(url: str) -> None:
    transport, seen = _transport({"/v1/models": 200})

    assert probe_inference(url, OLLAMA_PROBE_PATHS, transport=transport)

    assert [str(request.url) for request in seen] == [
        "http://host.docker.internal:1234/api/tags",
        "http://host.docker.internal:1234/v1/models",
    ]


def test_the_body_is_never_read() -> None:
    def endless() -> Iterator[bytes]:
        raise AssertionError("the probe must not read the body")
        yield b""  # pragma: no cover

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=endless())

    assert probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=httpx.MockTransport(handle))
