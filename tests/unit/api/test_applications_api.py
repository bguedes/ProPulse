"""Story 3.11: ``POST /api/offers/{ref}/application/mark-submitted``, one named action.

Epic 3 retro (S4): its body names the version the user pasted, refused when a newer one was frozen.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.applications import MarkedSubmitted
from propulse.domain.applications import ApplicationStatus, ApplicationTransition
from propulse.domain.packages import NewPackageSnapshot
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.package_rig import RED, Rig

PATH = "/api/offers/1/application/mark-submitted"
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
CLI = {"X-ProPulse-Client": "cli"}
EVENT = "application.status_changed"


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


def _adapted(rig: Rig) -> None:
    rig.add()
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")


def _copied(rig: Rig, versions: int = 1) -> None:
    """Adapt Offer #1 and freeze ``versions`` package versions of it."""
    _adapted(rig)
    assert rig.client.post("/api/offers/1/package").status_code == 200
    for version in range(2, versions + 1):
        latest = rig.snapshots.rows[-1]
        fields = latest.model_dump(exclude={"created_at", "package_version"})
        rig.snapshots.add(NewPackageSnapshot(**fields, package_version=version))


def _mark(
    rig: Rig,
    headers: dict[str, str] | None = None,
    version: int = 1,
    **kwargs: Any,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    client = TestClient(rig.client.app)
    if "json" not in kwargs and "content" not in kwargs:
        kwargs["json"] = {"package_version": version}
    return client.post(PATH, headers=APP if headers is None else headers, **kwargs)


def _error(response: Any) -> tuple[int, str, str]:  # noqa: ANN401 - an httpx response
    body = response.json()
    assert body["ok"] is False and body["data"] is None
    return response.status_code, body["error"]["code"], body["error"]["message"]


def _status(rig: Rig) -> ApplicationStatus:
    return rig.offers.applications[rig.offers.offers[0].id].status


def test_a_mark_after_a_copy_submits_the_latest_version(rig: Rig, sink: RecordingSink) -> None:
    _copied(rig, versions=2)

    response = _mark(rig, version=2)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert set(data) == {"status", "from_status", "package_version", "at"}
    assert (data["status"], data["from_status"], data["package_version"]) == (
        "submitted_manually",
        "identified",
        2,
    )
    assert data["at"].endswith("Z")
    assert _status(rig) is ApplicationStatus.SUBMITTED_MANUALLY
    assert [row.package_version for row in rig.transitions.rows] == [2]
    [entry] = sink.by_event(EVENT)
    assert entry.actor == "bruno"
    assert entry.offer_id == rig.offers.offers[0].id
    assert entry.payload == {
        "action": "mark_submitted",
        "from": "identified",
        "to": "submitted_manually",
        "package_version": 2,
    }
    assert entry.detail is None
    assert "First name" not in sink.dumps()  # no package text reaches the log


def test_the_command_line_may_mark_too(rig: Rig) -> None:
    _copied(rig)

    assert _mark(rig, CLI).status_code == 200


def test_a_mark_before_any_copy_is_not_frozen_and_writes_nothing(
    rig: Rig, sink: RecordingSink
) -> None:
    _adapted(rig)

    status, code, message = _error(_mark(rig))

    assert (status, code) == (409, "not_frozen")
    assert "run Copy Package" in message
    assert _status(rig) is ApplicationStatus.IDENTIFIED
    assert rig.transitions.rows == []
    assert sink.by_event(EVENT) == []


def test_a_second_mark_is_illegal_and_names_the_current_status(
    rig: Rig, sink: RecordingSink
) -> None:
    _copied(rig)
    assert _mark(rig).status_code == 200

    status, code, message = _error(_mark(rig))

    assert (status, code) == (409, "illegal_transition")
    assert message == "it is already marked as submitted"
    assert len(rig.transitions.rows) == 1
    assert len(sink.by_event(EVENT)) == 1


def test_a_lost_race_is_illegal_and_leaves_one_row(rig: Rig) -> None:
    _copied(rig)
    offer_id = rig.offers.offers[0].id

    def other_mark_wins() -> None:
        won = rig.offers.applications[offer_id].model_copy(
            update={"status": ApplicationStatus.SUBMITTED_MANUALLY}
        )
        rig.offers.applications[offer_id] = won
        rig.transitions.rows = [
            ApplicationTransition(
                application_id=won.id,
                action="mark_submitted",  # type: ignore[arg-type]
                from_status="identified",  # type: ignore[arg-type]
                to_status="submitted_manually",  # type: ignore[arg-type]
                package_version=1,
                at="2026-09-30T10:00:00Z",
            )
        ]

    rig.transitions.before_mark = other_mark_wins

    status, code, _ = _error(_mark(rig))

    assert (status, code) == (409, "illegal_transition")
    assert len(rig.transitions.rows) == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-ProPulse-Client": "page"},
        {"X-ProPulse-Client": "other"},
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-site"},
        {"X-ProPulse-Client": "cli", "Sec-Fetch-Site": "none"},
    ],
)
def test_another_site_or_a_bare_request_is_refused_and_writes_nothing(
    rig: Rig, sink: RecordingSink, headers: dict[str, str]
) -> None:
    _copied(rig)

    status, code, _ = _error(_mark(rig, headers))

    assert (status, code) == (403, "forbidden")
    assert _status(rig) is ApplicationStatus.IDENTIFIED
    assert rig.transitions.rows == []
    assert sink.by_event(EVENT) == []


def test_an_offer_without_an_application_is_refused_as_the_copy_is(rig: Rig) -> None:
    _copied(rig)
    rig.offers.applications.clear()

    status, code, _ = _error(_mark(rig))

    assert (status, code) == (409, "offer_not_hydrated")
    assert rig.transitions.rows == []


def test_an_unknown_offer_is_not_found_and_a_bad_ref_is_invalid(rig: Rig) -> None:
    client = TestClient(rig.client.app)

    body = {"package_version": 1}
    missing = client.post("/api/offers/9/application/mark-submitted", headers=APP, json=body)
    malformed = client.post("/api/offers/x/application/mark-submitted", headers=APP, json=body)

    assert _error(missing)[:2] == (404, "offer_not_found")
    assert _error(malformed)[:2] == (422, "invalid_input")


def test_a_store_failure_is_unavailable_and_recorded_by_type(rig: Rig, sink: RecordingSink) -> None:
    _copied(rig)
    rig.transitions.fail_mark = True

    status, code, message = _error(_mark(rig))

    assert (status, code) == (500, "store_unavailable")
    assert "failed to record" not in message  # the store's own message is not leaked
    [failed] = sink.by_event("api.request_failed")
    assert failed.payload == {"error_type": "StoreError"}
    assert _status(rig) is ApplicationStatus.IDENTIFIED


@pytest.mark.parametrize(
    "body",
    [
        {"json": {"status": "interview", "package_version": 1}},  # no field sets a status
        {"json": {}},
        {"json": {"package_version": 0}},
        {"json": {"package_version": -1}},
        {"json": {"package_version": "1"}},
        {"json": {"package_version": 1.5}},
        {"json": {"package_version": True}},
        {"json": {"package_version": None}},
        {"json": [1]},
        {"content": b""},
        {"content": b"not json"},
        {"content": b'{"package_version": 1' + b" " * 2048 + b"}"},
    ],
)
def test_a_missing_or_invalid_body_is_invalid_and_writes_nothing(
    rig: Rig, sink: RecordingSink, body: dict[str, Any]
) -> None:
    _copied(rig)

    status, code, message = _error(_mark(rig, **body))

    assert (status, code) == (422, "invalid_input")
    assert "package_version" in message
    assert _status(rig) is ApplicationStatus.IDENTIFIED
    assert rig.transitions.rows == []
    assert sink.by_event(EVENT) == []


def test_a_mark_of_an_older_version_is_refused_as_changed_and_writes_nothing(
    rig: Rig, sink: RecordingSink
) -> None:
    _copied(rig, versions=2)  # he copied v1 and pasted it, then copied v2

    status, code, message = _error(_mark(rig, version=1))

    assert (status, code) == (409, "package_changed")
    assert "v2" in message and "v1" in message
    assert "copy the package again, paste it, then mark" in message
    assert _status(rig) is ApplicationStatus.IDENTIFIED
    assert rig.transitions.rows == []
    assert sink.by_event(EVENT) == []


def test_a_mark_of_a_version_never_frozen_is_refused_as_changed_and_writes_nothing(
    rig: Rig, sink: RecordingSink
) -> None:
    _copied(rig, versions=2)

    status, code, message = _error(_mark(rig, version=3))

    assert (status, code) == (409, "package_changed")
    assert "the latest frozen package is v2, not v3" in message
    assert _status(rig) is ApplicationStatus.IDENTIFIED
    assert rig.transitions.rows == []
    assert sink.by_event(EVENT) == []


def test_a_mark_of_the_latest_version_records_that_version(rig: Rig) -> None:
    _copied(rig, versions=3)

    response = _mark(rig, version=3)

    assert response.status_code == 200, response.text
    assert response.json()["data"]["package_version"] == 3
    assert [row.package_version for row in rig.transitions.rows] == [3]


def test_the_route_answers_no_get(rig: Rig) -> None:
    _copied(rig)

    assert rig.client.get(PATH).status_code == 405
    assert rig.transitions.rows == []


def test_the_route_sits_behind_the_gate() -> None:
    blocked = Rig(gate=RED)
    with blocked.client:
        status, code, _ = _error(_mark(blocked))

    assert (status, code) == (503, "preconditions_failed")


def test_a_copy_never_changes_the_status(rig: Rig) -> None:
    _copied(rig)
    assert rig.client.post("/api/offers/1/package").status_code == 200

    assert _status(rig) is ApplicationStatus.IDENTIFIED
    assert rig.transitions.rows == []


def test_the_brief_states_what_was_submitted(rig: Rig) -> None:
    _copied(rig)
    before = rig.client.get("/api/offers/1/brief").json()["data"]["application"]
    assert before == {"status": "identified", "submitted": None, "package_version": 1}

    at = _mark(rig).json()["data"]["at"]

    after = rig.client.get("/api/offers/1/brief").json()["data"]["application"]
    assert after == {
        "status": "submitted_manually",
        "submitted": {"package_version": 1, "at": at},
        "package_version": 1,
    }


def test_the_route_declares_its_answer_and_its_required_body() -> None:
    schema = Rig().client.app.openapi()  # type: ignore[attr-defined]

    post = schema["paths"]["/api/offers/{ref}/application/mark-submitted"]["post"]
    assert post["requestBody"]["required"] is True
    body = post["requestBody"]["content"]["application/json"]["schema"]
    assert body["required"] == ["package_version"]
    assert body["additionalProperties"] is False
    assert body["properties"]["package_version"]["minimum"] == 1
    reference = post["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert reference.endswith("/MarkedSubmittedEnvelope")
    marked = schema["components"]["schemas"]["MarkedSubmitted"]
    assert set(marked["required"]) == {"status", "from_status", "package_version", "at"}
    assert {"403", "404", "409", "422", "500"} <= set(post["responses"])


def test_a_transition_without_a_version_is_never_answered() -> None:
    unversioned = ApplicationTransition(
        application_id="0192f7a0-0000-7000-8000-000000000000",  # type: ignore[arg-type]
        action="mark_submitted",  # type: ignore[arg-type]
        from_status="identified",  # type: ignore[arg-type]
        to_status="submitted_manually",  # type: ignore[arg-type]
        at="2026-09-30T10:00:00Z",
    )

    with pytest.raises(ValueError, match="names its package version"):
        MarkedSubmitted.of(unversioned)
