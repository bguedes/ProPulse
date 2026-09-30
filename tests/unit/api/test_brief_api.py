"""``GET /api/offers/{ref}/brief`` (story 3.9A): the Application Brief in one read."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.brief import BRIEF_PATH
from propulse.domain.brief import BriefView
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.jobs import JobStatus, NewJobEvent
from propulse.domain.llm import LlmRole
from propulse.pipeline.brief import PART_FAILED_EVENT
from propulse.ports.errors import StoreError, StoreUnavailable
from scripts.export_openapi import build_schema
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.answers import ANSWER_MARKER
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.package_rig import CLI, PAGE_URL, Rig
from tests.unit.api.support import report_green

UNKNOWN = "0190a0cf-41d9-7c3e-b854-acebc96fc3d0"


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


def _brief(rig: Rig, ref: str = "1") -> dict[str, Any]:
    response = rig.client.get(BRIEF_PATH.format(ref=ref))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["error"] is None
    data: dict[str, Any] = body["data"]
    return data


def _error(response: Any) -> tuple[int, str]:  # noqa: ANN401 - an httpx response
    body = response.json()
    assert body["ok"] is False and body["data"] is None
    return response.status_code, body["error"]["code"]


def _generate(rig: Rig) -> None:
    rig.gateway.script(adapted_document())
    response = rig.client.post("/api/offers/1/generate", headers={"X-ProPulse-Client": "app"})
    assert response.status_code == 202, response.text
    rig.drain()


def test_a_generated_package_answers_every_part_marked(rig: Rig, sink: RecordingSink) -> None:
    rig.add()
    _generate(rig)
    [adaptation] = rig.adaptations.rows
    [draft] = rig.drafts.rows
    rig.producers.rows = {
        (adaptation.run_key, "CV_ADAPTER"): ("anthropic", "claude-sonnet-5"),
        (draft.run_key, "ANSWER_DRAFTER"): ("ollama", "qwen3:14b"),
    }
    before = sink.dumps()

    data = _brief(rig)

    assert BriefView.model_validate(data).complete is True
    assert data["display_no"] == 1 and data["hydration"] == "pasted"
    assert data["score"]["target_language"] == "fr" and data["score"]["marker"] is None
    assert data["cv"]["marker"] == {
        "provider": "anthropic",
        "model": "claude-sonnet-5",
        "locality": "hosted",
    }
    assert data["cv"]["package_url"] == PAGE_URL
    assert data["cv"]["section_regularity"]["checks"] == 7
    assert data["rejection"] is None
    assert data["answers"]["marker"]["locality"] == "local"
    assert len(data["answers"]["views"]) == len(draft.answers)
    assert data["job"]["status"] == "finished" and data["job"]["summary"]["answers_result"] == "ok"
    assert data["field_list"]["fields"]
    assert sink.dumps() == before, "a read writes no entry"


def test_the_cv_carries_the_package_version_null_before_a_copy_then_the_frozen_one(
    rig: Rig,
) -> None:
    rig.add()
    _generate(rig)
    assert _brief(rig)["cv"]["package_version"] is None

    response = rig.client.post("/api/offers/1/package")
    assert response.status_code == 200, response.text

    assert _brief(rig)["cv"]["package_version"] == response.json()["data"]["package_version"] == 1


def test_a_snippet_only_offer_has_nulls_and_is_incomplete(rig: Rig) -> None:
    rig.add(hydration="snippet_only")

    data = _brief(rig)

    assert data["score"] is not None
    for part in ("cv", "rejection", "answers", "job"):
        assert data[part] is None
    assert data["complete"] is False


def test_the_offer_is_named_by_its_uuid_too(rig: Rig) -> None:
    rig.add()
    offer_id = rig.offers.offers[0].id

    assert _brief(rig, str(offer_id))["display_no"] == 1


def test_an_unknown_offer_is_404(rig: Rig) -> None:
    assert _error(rig.client.get(BRIEF_PATH.format(ref="7"))) == (404, "offer_not_found")
    assert _error(rig.client.get(BRIEF_PATH.format(ref=UNKNOWN))) == (404, "offer_not_found")


def test_a_malformed_ref_is_422(rig: Rig) -> None:
    assert _error(rig.client.get(BRIEF_PATH.format(ref="abc"))) == (422, "invalid_input")


def test_answers_that_cannot_be_read_are_null_and_recorded_without_text(
    rig: Rig, sink: RecordingSink
) -> None:
    rig.add()
    _generate(rig)
    rig.drafts.fail = True

    data = _brief(rig)

    assert data["answers"] is None
    assert data["cv"] is not None
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.payload == {"part": "answers", "error_type": "StoreError"}
    dumped = sink.dumps()
    assert ADAPTED_MARKER not in dumped and ANSWER_MARKER not in dumped


def test_markers_that_cannot_be_read_are_null(rig: Rig) -> None:
    rig.add()
    _generate(rig)
    rig.producers.fail = StoreError("down")

    data = _brief(rig)

    assert data["score"]["marker"] is None
    assert data["cv"]["marker"] is None
    assert data["answers"]["marker"] is None


class _Failing:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def brief(self, ref: UUID | int) -> BriefView:
        raise self.error


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (StoreUnavailable("PROPULSE-SECRET"), (500, "store_unavailable")),
        # any store failure on the Offer read is store_unavailable, as on the Offer routes
        (StoreError("PROPULSE-SECRET"), (500, "store_unavailable")),
        (RuntimeError("PROPULSE-SECRET"), (500, "offer_failed")),
    ],
)
def test_a_failure_reading_the_offer_answers_an_error_leaking_nothing(
    error: Exception, expected: tuple[int, str]
) -> None:
    app = create_app(lambda: report_green(True), brief=_Failing(error), ttl=0)
    with TestClient(app, headers=CLI) as client:
        response = client.get(BRIEF_PATH.format(ref="1"))

    assert _error(response) == expected
    assert "PROPULSE-SECRET" not in response.text


def test_the_route_declares_its_envelope() -> None:
    schema = build_schema()
    responses = schema["paths"]["/api/offers/{ref}/brief"]["get"]["responses"]
    ref = "#/components/schemas/"

    assert responses["200"]["content"]["application/json"]["schema"] == {
        "$ref": f"{ref}BriefViewEnvelope"
    }
    assert responses["404"]["content"]["application/json"]["schema"] == {
        "$ref": f"{ref}ErrorEnvelope"
    }
    brief = schema["components"]["schemas"]["BriefView"]["properties"]
    for part in ("score", "cv", "rejection", "answers", "field_list", "job", "complete"):
        assert part in brief
    assert "ModelMarker" in schema["components"]["schemas"]


def test_a_rejection_only_brief_shows_the_rejection_and_no_cv(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(*(adapted_document() for _ in range(3)))
    rig.gateway.replies = {**rig.gateway.replies, LlmRole.CLAIM_EXTRACTOR: [ClaimExtraction()]}
    assert rig.client.post("/api/offers/1/adapt").status_code != 200
    assert rig.rejections.rows

    data = _brief(rig)

    assert data["cv"] is None
    assert data["rejection"]["claims_failed"] is True
    assert data["rejection"]["package_url"] == PAGE_URL
    assert data["complete"] is False


def test_a_running_job_is_not_complete(rig: Rig) -> None:
    rig.add()
    _generate(rig)
    response = rig.client.post(
        "/api/offers/1/generate?force=true", headers={"X-ProPulse-Client": "app"}
    )
    assert response.status_code == 202, response.text
    job_id = UUID(response.json()["data"]["job_id"])
    rig.jobs.append(
        job_id,
        NewJobEvent(stage="adapt", status="running", annotation="Adapting"),
        status=JobStatus.RUNNING,
    )

    data = _brief(rig)

    assert data["job"]["status"] == "running"
    assert data["cv"] is not None and data["answers"] is not None
    assert data["complete"] is False
