"""The generation job routes (story 3.7): start, snapshot, and the server-sent event stream."""

import asyncio
import json
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api import jobs as jobs_api
from propulse.domain.jobs import JobStatus, JobSummary, NewJobEvent
from propulse.ports.errors import StoreError
from scripts.export_openapi import build_schema
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.package_rig import CLI, PAGE_URL, RED, Rig

APP = {"X-ProPulse-Client": "app"}
UNKNOWN = "0190a0cf-41d9-7c3e-b854-acebc96fc3d0"


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture(autouse=True)
def fast_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs_api, "POLL_S", 0.01)
    monkeypatch.setattr(jobs_api, "HEARTBEAT_S", 0.05)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _error(response: Any) -> tuple[int, str]:  # noqa: ANN401 - an httpx response
    body = response.json()
    assert body["ok"] is False and body["data"] is None
    return response.status_code, body["error"]["code"]


def _start(rig: Rig, path: str = "/api/offers/1/generate") -> dict[str, Any]:
    response = rig.client.post(path)
    assert response.status_code == 202, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


def _stream(rig: Rig, job_id: str, last: str | None = None) -> tuple[Any, list[str]]:
    headers = {} if last is None else {"Last-Event-ID": last}
    with rig.client.stream("GET", f"/api/jobs/{job_id}/events", headers=headers) as response:
        body = "".join(response.iter_text())
    return response, body.split("\n\n")


def _events(blocks: list[str]) -> list[tuple[int, dict[str, Any]]]:
    """Each ``id:``/``data:`` block of a stream, as its id and its data."""
    found = []
    for block in blocks:
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "id" in lines:
            found.append((int(lines["id"]), json.loads(lines["data"])))
    return found


def test_generate_answers_202_at_once_then_the_job_in_flight(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())

    first = _start(rig)
    second = _start(rig, "/api/offers/1/generate?force=true")

    assert first["created"] is True and second["created"] is False
    assert first["job_id"] == second["job_id"]
    assert first["display_no"] == 1
    assert rig.gateway.calls == []  # started, not run
    assert rig.worker.run_pending() == 1


def test_the_snapshot_answers_the_job_its_page_and_its_events(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    job_id = _start(rig)["job_id"]
    queued = rig.client.get(f"/api/jobs/{job_id}").json()["data"]
    rig.drain()

    response = rig.client.get(f"/api/jobs/{job_id}")

    assert (queued["status"], queued["result"], queued["events"]) == ("queued", None, [])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert (data["job_id"], data["display_no"], data["url"]) == (job_id, 1, PAGE_URL)
    assert (data["status"], data["result"], data["reason"], data["force"]) == (
        "finished",
        "ok",
        None,
        False,
    )
    assert data["summary"] == {
        "cache_hit": False,
        "tone_flags": 0,
        "keyword_flags": 0,
        "answers": 2,
        "answer_flags": 0,
        "answers_unchecked": 0,
        "answers_drafted": 2,
        "answers_kept": 0,
        "answer_flags_new": 0,
        "answers_result": "ok",
        "answers_reason": None,
        "cost_capped": False,
        "adapt_rejected": False,
    }
    assert [event["annotation"] for event in data["events"]] == [
        "Adapting CV for Offer #1",
        "Attempt 1 of 3",
        "CV adapted for Offer #1",
        "Drafting answers for Offer #1",
        "Attempt 1 of 3",
        "Answers drafted for Offer #1",
    ]
    assert [event["seq"] for event in data["events"]] == [1, 2, 3, 4, 5, 6]
    assert ADAPTED_MARKER not in response.text


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda rig: rig.add(hydration="snippet_only"), "offer_not_hydrated"),
        (lambda rig: rig.add(scored=False), "offer_not_scored"),
        (lambda rig: (rig.add(), setattr(rig.inputs, "versions", [])), "no_cv_imported"),
    ],
)
def test_a_missing_precondition_is_refused_and_no_job_exists(
    rig: Rig,
    setup: Any,  # noqa: ANN401
    code: str,
) -> None:
    setup(rig)

    response = rig.client.post("/api/offers/1/generate")

    assert _error(response) == (409, code)
    assert rig.jobs.jobs == {}


def test_a_score_of_another_text_is_refused_like_no_score(rig: Rig) -> None:
    """Story 9.1: the Score judged the snippet; the pasted text is not scored yet."""
    rig.add()
    [offer] = rig.offers.offers
    rig.offers._replace(offer.model_copy(update={"description": "Pasted after the Score."}))

    response = rig.client.post("/api/offers/1/generate")

    assert _error(response) == (409, "offer_not_scored")
    assert rig.jobs.jobs == {}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/api/offers/9/generate", (404, "offer_not_found")),
        ("/api/offers/not-a-ref/generate", (422, "invalid_input")),
        ("/api/offers/1/generate?force=maybe", (422, "invalid_input")),
    ],
)
def test_a_bad_request_is_refused(rig: Rig, path: str, expected: tuple[int, str]) -> None:
    rig.add()

    assert _error(rig.client.post(path)) == expected
    assert rig.jobs.jobs == {}


def test_generate_needs_the_client_header_and_the_same_origin(rig: Rig) -> None:
    rig.add()
    bare = TestClient(rig.client.app)

    assert _error(bare.post("/api/offers/1/generate")) == (403, "forbidden")
    cross = {**APP, "Sec-Fetch-Site": "cross-site"}
    assert _error(bare.post("/api/offers/1/generate", headers=cross)) == (403, "forbidden")
    assert bare.post("/api/offers/1/generate", headers=APP).status_code == 202


def test_generate_is_refused_while_the_gate_is_red() -> None:
    red = Rig(gate=RED)
    red.add()

    with red.client:
        response = red.client.post("/api/offers/1/generate")

    assert _error(response) == (503, "preconditions_failed")
    assert red.jobs.jobs == {}


@pytest.mark.parametrize("job_id", [UNKNOWN, "not-a-uuid"])
@pytest.mark.parametrize("suffix", ["", "/events"])
def test_an_unknown_job_is_404(rig: Rig, job_id: str, suffix: str) -> None:
    assert _error(rig.client.get(f"/api/jobs/{job_id}{suffix}")) == (404, "job_not_found")


def test_a_store_failure_on_the_snapshot_leaks_nothing(rig: Rig) -> None:
    def broken(job_id: UUID) -> object:
        raise StoreError("secret detail")

    rig.jobs.snapshot = broken  # type: ignore[method-assign, assignment]

    response = rig.client.get(f"/api/jobs/{UNKNOWN}")

    assert _error(response) == (500, "store_unavailable")
    assert "secret" not in response.text


def test_a_finished_job_is_replayed_whole_then_the_stream_closes(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    job_id = _start(rig)["job_id"]
    rig.drain()

    response, blocks = _stream(rig, job_id)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    events = _events(blocks)
    assert blocks[0] == "retry: 3000"  # first, before any event
    assert blocks[-2:] == ["event: end\ndata: {}", ""]  # then the stream closes
    snapshot = rig.client.get(f"/api/jobs/{job_id}").json()["data"]["events"]
    assert [seq for seq, _ in events] == [1, 2, 3, 4, 5, 6]
    assert [data for _, data in events] == snapshot  # the stream and the snapshot agree
    assert events[-1][1]["status"] == "ok"


def test_last_event_id_replays_only_the_later_events(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    job_id = _start(rig)["job_id"]
    rig.drain()

    _, blocks = _stream(rig, job_id, last="2")

    assert [seq for seq, _ in _events(blocks)] == [3, 4, 5, 6]


def test_a_finished_job_with_nothing_left_still_ends_the_stream(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    job_id = _start(rig)["job_id"]
    rig.drain()

    _, blocks = _stream(rig, job_id, last="6")

    assert blocks == ["retry: 3000", "event: end\ndata: {}", ""]


class Gone:
    """A request whose client disconnected."""

    async def is_disconnected(self) -> bool:
        return True


class Never:
    """A job service whose job never finishes; it counts the reads."""

    def __init__(self) -> None:
        self.reads = 0

    def job(self, job_id: UUID) -> object:
        self.reads += 1
        return SimpleNamespace(status=JobStatus.RUNNING)

    def events_after(self, job_id: UUID, seq: int) -> tuple[object, ...]:
        return ()


def test_the_stream_stops_once_the_client_disconnects() -> None:
    service = Never()

    async def collect() -> list[str]:
        stream = jobs_api.event_stream(
            service,  # type: ignore[arg-type]
            UUID(UNKNOWN),
            0,
            poll_s=0.0,
            heartbeat_s=1.0,
            request=Gone(),
        )
        return [chunk async for chunk in stream]

    assert asyncio.run(collect()) == ["retry: 3000\n\n"]
    assert service.reads == 0


def test_a_malformed_last_event_id_is_refused(rig: Rig) -> None:
    rig.add()
    job_id = _start(rig)["job_id"]

    response = rig.client.get(f"/api/jobs/{job_id}/events", headers={"Last-Event-ID": "x"})

    assert _error(response) == (422, "invalid_input")


def test_a_reconnect_gets_the_later_events_then_the_live_ones(rig: Rig) -> None:
    rig.add()
    job_id = _start(rig)["job_id"]
    job = UUID(job_id)
    for line in ("Adapting CV for Offer #1", "Attempt 1 of 3", "Attempt 1 of 3: tone check failed"):
        rig.jobs.append(job, NewJobEvent(stage="adapt", status="running", annotation=line))

    def finish() -> None:
        rig.jobs.append(job, NewJobEvent(stage="adapt", status="running", annotation="Attempt 2"))
        rig.jobs.finish(
            job,
            NewJobEvent(stage="adapt", status="ok", annotation="CV adapted for Offer #1"),
            result="ok",
            reason=None,
            summary=JobSummary(),
        )

    later = threading.Timer(0.2, finish)
    later.start()
    try:
        _, blocks = _stream(rig, job_id, last="3")
    finally:
        later.join()

    assert [seq for seq, _ in _events(blocks)] == [4, 5]
    assert any(block.startswith(": heartbeat") for block in blocks)  # quiet while it waited


def test_a_queued_job_is_streamed_live_as_the_worker_runs_it(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    job_id = _start(rig)["job_id"]

    later = threading.Timer(0.1, rig.drain)
    later.start()
    try:
        _, blocks = _stream(rig, job_id)
    finally:
        later.join()

    assert [data["annotation"] for _, data in _events(blocks)] == [
        "Adapting CV for Offer #1",
        "Attempt 1 of 3",
        "CV adapted for Offer #1",
        "Drafting answers for Offer #1",
        "Attempt 1 of 3",
        "Answers drafted for Offer #1",
    ]
    assert rig.jobs.jobs[UUID(job_id)].status is JobStatus.FINISHED


def test_a_store_failure_ends_the_stream_and_is_recorded(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    job_id = _start(rig)["job_id"]

    def broken(job: UUID, seq: int) -> object:
        raise StoreError("secret detail")

    rig.jobs.events_after = broken  # type: ignore[method-assign, assignment]

    response, blocks = _stream(rig, job_id)

    assert response.status_code == 200 and _events(blocks) == []
    [entry] = sink.by_event("api.request_failed")
    assert (entry.status, entry.payload) == ("job_stream_failed", {"error_type": "StoreError"})


def test_the_schema_types_the_job_routes() -> None:
    paths = build_schema()["paths"]
    ok = "#/components/schemas/"

    generate = paths["/api/offers/{ref}/generate"]["post"]["responses"]
    assert generate["202"]["content"]["application/json"]["schema"] == {
        "$ref": f"{ok}JobStartedEnvelope"
    }
    job = paths["/api/jobs/{job_id}"]["get"]["responses"]
    assert job["200"]["content"]["application/json"]["schema"] == {"$ref": f"{ok}JobEnvelope"}
    stream = paths["/api/jobs/{job_id}/events"]["get"]["responses"]
    assert stream["200"]["content"] == {"text/event-stream": {"schema": {"type": "string"}}}
    assert "event: end" in stream["200"]["description"]
    assert stream["404"]["content"]["application/json"]["schema"] == {"$ref": f"{ok}ErrorEnvelope"}
    assert set(generate) >= {"403", "404", "409", "422"}


def test_the_cli_client_header_is_accepted(rig: Rig) -> None:
    rig.add()

    response = TestClient(rig.client.app, headers=CLI).post("/api/offers/1/generate")

    assert response.status_code == 202


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 0), ("", 0), (" 7 ", 7), ("-1", None), ("1.5", None), ("9" * 19, None)],
)
def test_last_event_id_parsing(value: str | None, expected: int | None) -> None:
    assert jobs_api.parse_last_event_id(value) == expected


def test_the_offer_detail_carries_its_latest_job_and_the_list_does_not(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    before = rig.client.get("/api/offers/1").json()["data"]
    job_id = _start(rig)["job_id"]
    queued = rig.client.get("/api/offers/1").json()["data"]
    rig.drain()

    finished = rig.client.get("/api/offers/1").json()["data"]
    listed = rig.client.get("/api/offers?all=true").json()["data"]

    assert before["job"] is None
    assert queued["job"] == {"job_id": job_id, "status": "queued", "result": None, "scope": "full"}
    assert finished["job"] == {
        "job_id": job_id,
        "status": "finished",
        "result": "ok",
        "scope": "full",
    }
    assert listed and all("job" not in item for item in listed)


def test_the_schema_types_the_offer_detail_job() -> None:
    schemas = build_schema()["components"]["schemas"]

    assert "job" in schemas["OfferDTO"]["properties"]
    assert set(schemas["OfferJob"]["properties"]) == {"job_id", "status", "result", "scope"}
    assert "job" not in schemas["OfferSummary"]["properties"]


def test_an_unreadable_jobs_store_answers_the_detail_with_no_job(
    rig: Rig, sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add()

    def unreadable(offer_id: UUID) -> None:
        raise StoreError("the store failed to read the generation jobs")

    monkeypatch.setattr(rig.jobs, "latest_for_offer", unreadable)

    response = rig.client.get("/api/offers/1")

    assert response.status_code == 200
    assert response.json()["data"]["job"] is None
    (entry,) = sink.by_event("api.request_failed")
    assert (entry.status, entry.payload) == ("latest_job_failed", {"error_type": "StoreError"})
