"""Story 4.5: ``POST /api/offers/{ref}/ensemble/override``, and ``chosen`` on every run view."""

import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.api.ensemble import MAX_OVERRIDE_BODY_BYTES, parse_override
from propulse.api.gate import ServeMode
from propulse.domain.ensemble import CvCandidate, EnsembleAdapter, EnsembleRun, GatedCandidate
from propulse.domain.ensemble_override import EnsembleOverride
from propulse.domain.ensemble_record import EnsembleRecord, record_of
from propulse.domain.offers import Offer
from propulse.ports.errors import (
    ApplicationSubmitted,
    NotSelectable,
    OfferNotFound,
    OverrideInputsChanged,
    OverrideStale,
    StoreError,
)
from tests.fixtures.adaptation import ADAPTED_MARKER, adapted_document
from tests.fixtures.ensemble import decision_for
from tests.fixtures.package_rig import CLI, GREEN
from tests.fixtures.scoring import offer
from tests.unit.api.support import report_green

PATH = "/api/offers/3/ensemble/override"
LATEST = "/api/offers/3/ensemble/latest"
RUN = "/api/offers/3/ensemble"
APP = {"X-ProPulse-Client": "app"}
TARGET = offer(3)
RUN_ID = UUID("01a1014b-0000-7000-8000-0000000000bb")
ATS, RECRUITER, BALANCED = EnsembleAdapter


def _record() -> EnsembleRecord:
    """A stored run where the Judge picked ats over recruiter and balanced."""
    adapters = list(EnsembleAdapter)
    run = EnsembleRun(
        candidates=tuple(
            CvCandidate(adapter=a, role=a.role, cv=adapted_document(), duration_ms=10)
            for a in adapters
        ),
        survivors=tuple(
            GatedCandidate(adapter=a, role=a.role, cv=adapted_document(), duration_ms=10)
            for a in adapters
        ),
        decision=decision_for(adapters, winner=ATS),
        judge_duration_ms=5,
    )
    new = record_of(run, offer_id=TARGET.id, run_key="a" * 16, config_version="b" * 16)
    return EnsembleRecord.model_validate(
        {**new.model_dump(), "id": RUN_ID, "created_at": "2026-10-03T07:00:00.000Z"}
    )


RECORD = _record()


class FakeRunner:
    def run(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord]:
        return TARGET, RECORD

    def latest(self, ref: UUID | int) -> tuple[Offer, EnsembleRecord | None]:
        return TARGET, RECORD


class FakeOverrider:
    """Records each choice; the live one is the last; raises ``error`` when set."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.choices: list[tuple[UUID | int, UUID, EnsembleAdapter]] = []
        self.live_error: Exception | None = None

    def live(self, offer: Offer, record: EnsembleRecord) -> EnsembleAdapter | None:
        if self.live_error is not None:
            raise self.live_error
        return self.choices[-1][2] if self.choices else None

    def choose(
        self, ref: UUID | int, run_id: UUID, adapter: EnsembleAdapter
    ) -> tuple[Offer, EnsembleRecord, EnsembleOverride]:
        if self.error is not None:
            raise self.error
        self.choices.append((ref, run_id, adapter))
        stored = EnsembleOverride(
            id=UUID(int=7),
            application_id=UUID(int=8),
            offer_id=TARGET.id,
            ensemble_run_id=run_id,
            from_adapter=ATS,
            to_adapter=adapter,
            adaptation_run_key="c" * 16,
            chosen_at="2026-10-03T07:01:00.000Z",
        )
        return TARGET, RECORD, stored


def _client(overrider: FakeOverrider | None, green: bool = True) -> TestClient:
    report = GREEN if green else report_green(False)
    return TestClient(
        create_app(
            lambda: report,
            ensemble=FakeRunner(),
            ensemble_overrides=overrider,
            mode=ServeMode.NORMAL,
            ttl=0,
        )
    )


def _body(adapter: str = "recruiter", run_id: UUID = RUN_ID) -> dict[str, str]:
    return {"run_id": str(run_id), "adapter": adapter}


def test_the_route_records_the_choice_and_answers_the_run_with_chosen_set() -> None:
    overrider = FakeOverrider()

    response = _client(overrider).post(PATH, headers=APP, json=_body())

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["run_id"] == str(RUN_ID)
    assert data["chosen"] == "recruiter"
    assert data["judge_winner"] == "ats" and data["winner"] == "ats"  # the Judge's unchanged
    assert overrider.choices == [(3, RUN_ID, RECRUITER)]
    assert ADAPTED_MARKER not in response.text


def test_the_cli_may_choose_too_and_the_route_works_while_the_gate_is_red() -> None:
    overrider = FakeOverrider()

    response = _client(overrider, green=False).post(PATH, headers=CLI, json=_body("balanced"))

    assert response.status_code == 200  # no model is called
    assert response.json()["data"]["chosen"] == "balanced"


def test_the_latest_run_carries_the_live_choice_and_the_judges_pick() -> None:
    overrider = FakeOverrider()
    client = _client(overrider)

    before = client.get(LATEST).json()["data"]
    client.post(PATH, headers=APP, json=_body())
    after = client.get(LATEST).json()["data"]
    ran = client.post(RUN, headers=CLI).json()["data"]

    assert (before["chosen"], before["judge_winner"]) == (None, "ats")
    assert (after["chosen"], after["judge_winner"]) == ("recruiter", "ats")
    assert ran["chosen"] == "recruiter"  # the same run's view, wherever it is read


def test_without_an_overrider_there_is_no_route_and_no_choice() -> None:
    client = _client(None)

    assert client.post(PATH, headers=APP, json=_body()).status_code in (404, 405)
    assert client.get(LATEST).json()["data"]["chosen"] is None


def test_a_stale_run_is_refused_409() -> None:
    response = _client(FakeOverrider(OverrideStale(3))).post(PATH, headers=APP, json=_body())

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "override_stale"
    assert "read the run again" in error["message"]


@pytest.mark.parametrize(
    ("error", "code", "remedy"),
    [
        (OverrideInputsChanged(3), "override_inputs_changed", "re-run the Ensemble"),
        (ApplicationSubmitted(3), "application_submitted", "already marked submitted"),
    ],
)
def test_changed_inputs_and_a_submitted_application_are_refused_409_with_their_remedy(
    error: Exception, code: str, remedy: str
) -> None:
    response = _client(FakeOverrider(error)).post(PATH, headers=APP, json=_body())

    assert response.status_code == 409
    assert response.json()["error"]["code"] == code
    assert remedy in response.json()["error"]["message"]


def test_the_answer_carries_the_override_recorded_not_a_fresh_read() -> None:
    overrider = FakeOverrider()
    overrider.live_error = StoreError("not read")

    response = _client(overrider).post(PATH, headers=APP, json=_body("balanced"))

    assert response.status_code == 200
    assert response.json()["data"]["chosen"] == "balanced"


def test_an_unkept_candidate_is_refused_422() -> None:
    response = _client(FakeOverrider(NotSelectable("balanced"))).post(
        PATH, headers=APP, json=_body("balanced")
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "not_selectable"


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (OfferNotFound(3), 404, "offer_not_found"),
        (StoreError("secret detail"), 500, "store_unavailable"),
    ],
)
def test_other_failures_are_classified_without_leaking(
    error: Exception, status: int, code: str
) -> None:
    response = _client(FakeOverrider(error)).post(PATH, headers=APP, json=_body())

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "secret detail" not in response.text


def test_a_failed_read_of_the_live_choice_is_a_store_error() -> None:
    overrider = FakeOverrider()
    overrider.live_error = StoreError("secret detail")

    response = _client(overrider).get(LATEST)

    assert response.status_code == 500
    assert "secret detail" not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-ProPulse-Client": "page"},
        {**APP, "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_the_guard_refuses_without_the_header_or_from_another_site(
    headers: dict[str, str],
) -> None:
    overrider = FakeOverrider()

    response = _client(overrider).post(PATH, headers=headers, json=_body())

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert overrider.choices == []


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps({"adapter": "recruiter"}).encode(),
        json.dumps({"run_id": "nope", "adapter": "recruiter"}).encode(),
        json.dumps({"run_id": str(RUN_ID), "adapter": "judge"}).encode(),
        json.dumps({"run_id": str(RUN_ID), "adapter": "ats", "force": True}).encode(),
        b" " * (MAX_OVERRIDE_BODY_BYTES + 1),
    ],
)
def test_a_body_that_is_not_exactly_the_choice_is_invalid(body: bytes) -> None:
    overrider = FakeOverrider()

    response = _client(overrider).post(
        PATH, headers={**APP, "Content-Type": "application/json"}, content=body
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
    assert overrider.choices == []


def test_a_bad_ref_is_invalid() -> None:
    response = _client(FakeOverrider()).post(
        "/api/offers/x!/ensemble/override", headers=APP, json=_body()
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"


def test_parse_override_reads_exactly_the_choice() -> None:
    parsed = parse_override(json.dumps(_body("ats")).encode())

    assert parsed is not None and (parsed.run_id, parsed.adapter) == (RUN_ID, ATS)
    assert parse_override(b"{}") is None
