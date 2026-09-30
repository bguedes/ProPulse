"""The local inference probe: Ollama's path, then LM Studio's, and the models they list."""

from collections.abc import Callable, Iterator

import httpx
import pytest

from propulse.adapters.llm.probe import (
    LMSTUDIO_PROBE_PATHS,
    MAX_LISTING_BYTES,
    NOT_ANSWERING,
    OLLAMA_PROBE_PATHS,
    PROBE_TIMEOUT_SECONDS,
    ProbeResult,
    probe_inference,
)
from tests.fixtures.cv.fakes import Clock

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

    assert probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=transport).answered

    assert [str(request.url) for request in seen] == [f"{BASE}/api/tags"]
    assert all(request.method == "GET" for request in seen)


def test_the_lm_studio_paths_try_only_its_listing() -> None:
    transport, seen = _transport({"/api/tags": 200, "/v1/models": 200})

    assert LMSTUDIO_PROBE_PATHS == ("/v1/models",)
    assert probe_inference(f"{BASE}/v1", LMSTUDIO_PROBE_PATHS, transport=transport).answered

    assert [request.url.path for request in seen] == ["/v1/models"]


def test_the_lm_studio_paths_fail_when_only_ollamas_listing_answers() -> None:
    transport, seen = _transport({"/api/tags": 200})

    assert not probe_inference(BASE, LMSTUDIO_PROBE_PATHS, transport=transport).answered

    assert [request.url.path for request in seen] == ["/v1/models"]


def test_lm_studio_only_passes() -> None:
    transport, seen = _transport({"/api/tags": 404, "/v1/models": 200})

    assert probe_inference(f"{BASE}/", OLLAMA_PROBE_PATHS, transport=transport).answered

    assert [request.url.path for request in seen] == ["/api/tags", "/v1/models"]


@pytest.mark.parametrize("status", [404, 500, 301])
def test_any_other_status_fails(status: int) -> None:
    transport, seen = _transport({"/api/tags": status, "/v1/models": status})

    assert not probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=transport).answered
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

    assert not probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=transport).answered
    assert len(seen) == 2


@pytest.mark.parametrize("url", ["", "not a url", "ftp://host:1", "http://"])
def test_an_unusable_url_fails_without_raising(url: str) -> None:
    transport, _ = _transport({"/api/tags": 200})

    assert not probe_inference(url, OLLAMA_PROBE_PATHS, transport=transport).answered


def test_each_request_gets_only_what_is_left_of_one_deadline() -> None:
    clock = Clock(50.0)
    timeouts: list[dict[str, float | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        clock.now += 1.5  # the first path eats most of the budget
        return httpx.Response(404)

    transport = httpx.MockTransport(handle)
    assert not probe_inference(
        BASE, OLLAMA_PROBE_PATHS, timeout=2.0, transport=transport, clock=clock
    ).answered

    assert [timeout["read"] for timeout in timeouts] == [2.0, 0.5]


def test_a_spent_deadline_skips_the_second_path() -> None:
    clock = Clock(50.0)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        clock.now += 2.0
        return httpx.Response(404)

    transport = httpx.MockTransport(handle)
    assert not probe_inference(
        BASE, OLLAMA_PROBE_PATHS, timeout=2.0, transport=transport, clock=clock
    ).answered

    assert seen == ["/api/tags"]


@pytest.mark.parametrize(
    "url",
    ["http://host.docker.internal:1234/v1", "http://host.docker.internal:1234/v1/?x=1#frag"],
)
def test_a_path_in_the_base_url_is_ignored(url: str) -> None:
    transport, seen = _transport({"/v1/models": 200})

    assert probe_inference(url, OLLAMA_PROBE_PATHS, transport=transport).answered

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

    assert probe_inference(BASE, OLLAMA_PROBE_PATHS, transport=httpx.MockTransport(handle)).answered


def _listing(path: str, body: object) -> httpx.MockTransport:
    """Answers ``path`` with ``body`` (JSON unless bytes); 404 on any other path."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path != path:
            return httpx.Response(404)
        if isinstance(body, bytes):
            return httpx.Response(200, content=body)
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handle)


LM_STUDIO_LISTING = {"object": "list", "data": [{"id": "openai/gpt-oss-20b"}, {"id": "qwen/q3"}]}
OLLAMA_LISTING = {"models": [{"name": "qwen3:14b"}, {"name": "llama3:latest"}]}


def test_every_listed_model_is_ready() -> None:
    transport = _listing("/v1/models", LM_STUDIO_LISTING)

    result = probe_inference(
        BASE, LMSTUDIO_PROBE_PATHS, ("openai/gpt-oss-20b", "qwen/q3"), transport=transport
    )

    assert result == ProbeResult(answered=True)
    assert result.ready


def test_each_missing_model_is_named_in_order() -> None:
    transport = _listing("/v1/models", LM_STUDIO_LISTING)

    result = probe_inference(
        BASE, LMSTUDIO_PROBE_PATHS, ("b/two", "openai/gpt-oss-20b", "a/one"), transport=transport
    )

    assert result == ProbeResult(answered=True, missing=("b/two", "a/one"))
    assert not result.ready


def test_ollamas_tags_listing_names_models_and_an_untagged_name_means_latest() -> None:
    transport = _listing("/api/tags", OLLAMA_LISTING)

    result = probe_inference(
        BASE, OLLAMA_PROBE_PATHS, ("qwen3:14b", "llama3", "qwen3:32b"), transport=transport
    )

    assert result == ProbeResult(answered=True, missing=("qwen3:32b",))


def test_ollamas_openai_listing_is_read_by_id() -> None:
    transport = _listing("/v1/models", {"data": [{"id": "qwen3:14b"}]})

    result = probe_inference(BASE, OLLAMA_PROBE_PATHS, ("qwen3:14b",), transport=transport)

    assert result.ready


@pytest.mark.parametrize(
    "body",
    [
        b"<html>hello</html>",
        b"\xff\xfe",
        {"data": "nope"},
        {"data": [{"name": "no id"}]},
        {"models": [{"name": "x"}]},  # Ollama's shape on LM Studio's path
        [],
        b"x" * (MAX_LISTING_BYTES + 1),
    ],
    ids=["html", "not-utf8", "not-a-list", "no-id", "other-shape", "array", "too-large"],
)
def test_an_unparseable_listing_answers_but_confirms_no_model(body: object) -> None:
    transport = _listing("/v1/models", body)

    result = probe_inference(BASE, LMSTUDIO_PROBE_PATHS, ("qwen/q3",), transport=transport)

    assert result == ProbeResult(answered=True, unreadable=True)
    assert not result.ready


def test_a_server_that_does_not_answer_lists_nothing() -> None:
    transport, _ = _transport({})

    result = probe_inference(BASE, LMSTUDIO_PROBE_PATHS, ("qwen/q3",), transport=transport)

    assert result == NOT_ANSWERING
    assert not result.ready


class _Drip(httpx.SyncByteStream):
    """A listing that sends one byte per second of the fake clock, forever."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def __iter__(self) -> Iterator[bytes]:
        while True:
            self.clock.now += 1.0
            yield b" "


def test_a_dripping_listing_stops_at_the_deadline() -> None:
    clock = Clock(50.0)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=_Drip(clock)))

    result = probe_inference(
        BASE, LMSTUDIO_PROBE_PATHS, ("qwen/q3",), timeout=2.0, transport=transport, clock=clock
    )

    assert result == NOT_ANSWERING
    assert clock.now <= 53.0
