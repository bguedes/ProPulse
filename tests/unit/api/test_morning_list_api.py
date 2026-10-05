"""The morning list's API (story 2.6): the slim list, the age, the dream flag, the envelopes."""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.watcher import WATCHER_PATH, WATCHER_RUN_PATH
from propulse.domain.ids import uuid7
from propulse.domain.offers import Offer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.scoring import OfferScore
from propulse.domain.watcher import WatcherRun, WatcherState, WatcherTrigger, watcher_state
from propulse.pipeline.manual_offer import DREAM_CHANGED_EVENT, ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.pipeline.results import StageResult
from propulse.ports.errors import StoreUnavailable, WatcherBusy
from scripts.export_openapi import build_schema
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import NOW, MemoryCriteria, MemoryScores, criteria_version, new_score

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
TEXT = "PROPULSE-OFFER-TEXT: we are hiring."


class Scorer:
    """Scores each Offer with ``by_no[display_no]``."""

    def __init__(self, scores: MemoryScores) -> None:
        self.scores = scores
        self.by_no: dict[int, int] = {}

    def __call__(self, offer: Offer, *, force: bool = False) -> StageResult[OfferScore]:
        stored = self.scores.add(
            new_score(offer.id, score=self.by_no.get(offer.display_no, 80), text=offer)
        )
        return StageResult(status="ok", artifact=stored)


class Rig:
    def __init__(self) -> None:
        self.offers = MemoryOffers()
        self.scores = MemoryScores()
        self.criteria = MemoryCriteria(criteria_version().criteria)
        self.scorer = Scorer(self.scores)
        self.now = NOW
        self.scoring = OfferScoring(
            self.offers,
            self.scores,
            self.criteria,
            self.scorer,
            threshold=50,
            clock=lambda: self.now,
        )
        app = create_app(
            lambda: GREEN,
            offers=ManualOfferService(self.offers),
            scoring=self.scoring,
            criteria=self.scoring,
            ttl=0,
        )
        self.client = TestClient(app, headers=CLI)

    def add(self, number: int, score: int | None = None) -> None:
        body = {
            "url": f"https://example.com/{number}",
            "title": f"Architect {number}",
            "company": f"Corp {number}",
            "location": "Paris",
            "text": TEXT,
        }
        assert self.client.post("/api/offers", json=body).status_code == 201
        if score is not None:
            self.scorer.by_no[number] = score
            assert self.client.post(f"/api/offers/{number}/score").status_code == 200

    def listing(self) -> list[dict[str, Any]]:
        response = self.client.get("/api/offers")
        assert response.status_code == 200
        data: list[dict[str, Any]] = response.json()["data"]
        return data


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


# ----------------------------------------------------------------------------- the list


def test_the_list_is_ranked_with_the_unscored_last_and_carries_the_bands(rig: Rig) -> None:
    rig.add(1, 72)
    rig.add(2)
    rig.add(3, 94)
    rig.add(4, 60)

    listed = rig.listing()

    assert [row["display_no"] for row in listed] == [3, 1, 4, 2]
    assert [row.get("score_band") for row in listed] == ["high", "mid", "low", None]
    assert "score" not in listed[3]


def test_the_list_omits_the_text_and_the_detail_keeps_it(rig: Rig) -> None:
    rig.add(1, 90)

    listed = rig.listing()[0]
    detail = rig.client.get("/api/offers/1").json()["data"]

    assert not {"description", "field_list"} & listed.keys()
    assert detail["description"] == TEXT
    assert detail["field_list"]["ats"] == "unknown"
    assert "job" not in listed and "job" in detail
    assert "answers" not in listed and "answers" in detail
    assert "posting_match" not in listed and detail["posting_match"] is None
    detail_only = {
        "description",
        "field_list",
        "form_readability",
        "job",
        "answers",
        "posting_match",
        "auto_match",
        "prefill_readiness",
        "latest_prefill",
        "generation_readiness",
    }
    assert {key: value for key, value in detail.items() if key not in detail_only} == listed


def test_every_row_carries_its_age_label_aging_and_dream_flag(rig: Rig) -> None:
    rig.add(1)  # first seen 2026-09-24T00:00Z by the memory store; now is 2026-09-25T08:00Z

    row = rig.listing()[0]

    assert (row["age_label"], row["is_aging"], row["is_dream"]) == ("1d", False, False)


def test_the_age_and_aging_follow_the_injected_clock(rig: Rig) -> None:
    rig.add(1)
    rig.now = datetime(2026, 10, 2, 0, 1, tzinfo=UTC)

    row = rig.listing()[0]

    assert (row["age_label"], row["is_aging"]) == ("8d", True)


def test_without_scoring_the_list_is_unscored_and_aged_by_the_router_clock() -> None:
    offers = MemoryOffers()
    app = create_app(lambda: GREEN, offers=ManualOfferService(offers), ttl=0)
    with TestClient(app, headers=CLI) as client:
        body = {"url": "https://e.com/1", "title": "T", "company": "C", "text": TEXT}
        client.post("/api/offers", json=body)
        row = client.get("/api/offers").json()["data"][0]

    assert "description" not in row
    assert row["age_label"].endswith(("m", "h", "d"))
    assert row["is_dream"] is False


# ---------------------------------------------------------------------------- the dream


@pytest.mark.parametrize("headers", [CLI, APP, {"X-ProPulse-Client": "app"}])
def test_the_dream_flag_is_set_persisted_and_audited(
    rig: Rig, sink: RecordingSink, headers: dict[str, str]
) -> None:
    rig.add(1, 90)

    response = rig.client.put("/api/offers/1/dream", json={"is_dream": True}, headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["is_dream"] is True
    assert response.json()["data"]["description"] == TEXT
    assert rig.listing()[0]["is_dream"] is True
    assert rig.client.get("/api/offers/1").json()["data"]["is_dream"] is True
    changed = sink.by_event(DREAM_CHANGED_EVENT)
    assert len(changed) == 1
    assert changed[0].actor == "bruno"
    assert changed[0].payload == {"display_no": 1, "is_dream": True}


def test_re_setting_the_same_flag_records_nothing(rig: Rig, sink: RecordingSink) -> None:
    rig.add(1)
    rig.client.put("/api/offers/1/dream", json={"is_dream": True})
    rig.client.put("/api/offers/1/dream", json={"is_dream": True})
    response = rig.client.put("/api/offers/1/dream", json={"is_dream": False})

    assert response.json()["data"]["is_dream"] is False
    changed = sink.by_event(DREAM_CHANGED_EVENT)
    assert [entry.payload["is_dream"] for entry in changed] == [True, False]


@pytest.mark.parametrize(
    "headers",
    [
        {"X-ProPulse-Client": ""},
        {"X-ProPulse-Client": "browser"},
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
        {"X-ProPulse-Client": "cli", "Sec-Fetch-Site": "same-site"},
    ],
)
def test_a_dream_change_needs_the_client_header_and_the_same_origin(
    rig: Rig, headers: dict[str, str]
) -> None:
    rig.add(1)

    response = rig.client.put("/api/offers/1/dream", json={"is_dream": True}, headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert rig.listing()[0]["is_dream"] is False


@pytest.mark.parametrize(
    "body",
    [b"", b"[]", b'{"is_dream": "yes"}', b'{"is_dream": 1}', b'{"is_dream": true, "x": 1}', b"{}"],
)
def test_a_bad_dream_body_is_invalid_and_changes_nothing(rig: Rig, body: bytes) -> None:
    rig.add(1)

    response = rig.client.put("/api/offers/1/dream", content=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
    assert rig.listing()[0]["is_dream"] is False


def test_a_dream_change_names_a_bad_or_unknown_ref(rig: Rig) -> None:
    bad = rig.client.put("/api/offers/abc/dream", json={"is_dream": True})
    unknown = rig.client.put("/api/offers/7/dream", json={"is_dream": True})
    by_uuid = rig.client.put(f"/api/offers/{uuid7()}/dream", json={"is_dream": True})

    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "invalid_input")
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "offer_not_found")
    assert by_uuid.status_code == 404


def test_a_store_failure_on_a_dream_change_leaks_nothing(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add(1)

    def broken(offer_id: object, is_dream: bool) -> None:
        raise StoreUnavailable("disk I/O error at /data/propulse.db")

    monkeypatch.setattr(rig.offers, "set_dream", broken)
    response = rig.client.put("/api/offers/1/dream", json={"is_dream": True})

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "store_unavailable"
    assert "/data" not in response.text


# -------------------------------------------------------------------------- the Watcher


class Watcher:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.runs: list[WatcherRun] = []

    def run(self, trigger: WatcherTrigger, since: date | None = None) -> WatcherRun:
        if self.error is not None:
            raise self.error
        start = datetime(2026, 9, 25, 6, 0, tzinfo=UTC)
        run = WatcherRun(
            id=uuid7(),
            started_at=start,
            finished_at=start + timedelta(seconds=3),
            trigger=trigger,
            status="ok",
        )
        self.runs.append(run)
        return run

    def state(self) -> WatcherState:
        latest = self.runs[-1] if self.runs else None
        return watcher_state(latest, latest)


def test_the_app_may_run_the_watcher_from_its_own_page() -> None:
    watcher = Watcher()
    with TestClient(create_app(lambda: GREEN, watcher=watcher, ttl=0)) as client:
        response = client.post(WATCHER_RUN_PATH, headers=APP)
        state = client.get(WATCHER_PATH).json()["data"]

    assert response.status_code == 200
    assert response.json()["data"]["trigger"] == "manual"
    assert state["last_run"]["finished_at"] == "2026-09-25T06:00:03Z"


@pytest.mark.parametrize(
    "headers",
    [
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
        {"X-ProPulse-Client": "web"},
    ],
)
def test_a_cross_site_or_unknown_client_cannot_run_the_watcher(headers: dict[str, str]) -> None:
    watcher = Watcher()
    with TestClient(create_app(lambda: GREEN, watcher=watcher, ttl=0)) as client:
        response = client.post(WATCHER_RUN_PATH, headers=headers)

    assert response.status_code == 403
    assert watcher.runs == []


def test_a_busy_watcher_is_a_409_for_the_app_too() -> None:
    watcher = Watcher(WatcherBusy("a Watcher run is in progress: try again when it finishes"))
    with TestClient(create_app(lambda: GREEN, watcher=watcher, ttl=0)) as client:
        response = client.post(WATCHER_RUN_PATH, headers=APP)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "watcher_busy"


# ------------------------------------------------------------------------ the envelopes


def _ok_schema(schema: dict[str, Any], path: str, method: str) -> str:
    content = schema["paths"][path][method]["responses"]["200"]["content"]
    ref: str = content["application/json"]["schema"]["$ref"]
    return ref.rsplit("/", 1)[-1]


@pytest.mark.parametrize(
    ("path", "method", "envelope"),
    [
        ("/api/offers", "get", "OfferListEnvelope"),
        ("/api/offers/{ref}", "get", "OfferEnvelope"),
        ("/api/offers/{ref}/dream", "put", "OfferEnvelope"),
        ("/api/watcher", "get", "WatcherStateEnvelope"),
        ("/api/watcher/run", "post", "WatcherRunEnvelope"),
    ],
)
def test_the_routes_declare_their_envelopes(path: str, method: str, envelope: str) -> None:
    assert _ok_schema(build_schema(), path, method) == envelope


def test_the_list_item_schema_has_no_description_and_always_the_computed_fields() -> None:
    schemas = build_schema()["components"]["schemas"]
    summary = schemas["OfferSummary"]

    assert "description" not in summary["properties"]
    assert "description" in schemas["OfferDTO"]["properties"]
    assert {"is_dream", "is_aging", "age_label"} <= set(summary["required"])
    assert "score" not in summary["required"]
    assert "remedy" in schemas["WatcherRunReport"]["required"]
