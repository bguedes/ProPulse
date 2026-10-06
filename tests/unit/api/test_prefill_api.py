"""Stories 6.5 and 9.5 on the routes: the press (a read, then the fill) on request, its
refusals, and the Brief and the detail naming whether it may run and what the last one did; a
read never fills anything."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.domain.driver import FALLBACK_BANNERS, DriverStatus
from propulse.domain.prefill_press import PrefillStep, PressResult
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.prefill_flow import PrefillPress
from propulse.ports.errors import PrefillInProgress, StoreUnavailable
from tests.fixtures.adaptation import adapted_document
from tests.fixtures.observed import LEVER_APPLY, REAL_QUESTION, REAL_SHORT_QUESTION
from tests.fixtures.package_rig import CLI, GREEN, Rig

PREFILL = "/api/offers/{n}/form/prefill"
ANSWER = "I took a retrieval platform to production."
SHORT = "Because the team ships to production."


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def _prefill(rig: Rig, number: int = 1) -> Any:  # noqa: ANN401 - an httpx response
    return rig.client.post(PREFILL.format(n=number))


def _outcome(response: Any) -> Any:  # noqa: ANN401 - the press's fill outcome, as JSON
    data = response.json()["data"]
    assert data["result"] == "filled", data
    return data["prefill"]


def _adapt(rig: Rig) -> None:
    rig.gateway.script(adapted_document())
    rig.client.post("/api/offers/1/adapt")


def _ready(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _adapt(rig)
    rig.client.post("/api/offers/1/form/read")
    rig.answers.edit(1, REAL_QUESTION, ANSWER)
    rig.answers.edit(1, REAL_SHORT_QUESTION, SHORT)
    rig.driver.fill_status = DriverStatus.OK


def test_a_prefill_answers_its_outcome_and_never_a_value(rig: Rig) -> None:
    _ready(rig)

    response = _prefill(rig)

    body = response.json()
    assert response.status_code == 200 and body["ok"] is True
    assert body["data"]["step"] == "read_then_fill" and body["data"]["job_id"] is None
    assert body["data"]["read"]["status"] == "ok" and body["data"]["read"]["stored"] is True
    data = _outcome(response)
    assert data["package_version"] == 1 and data["status"] == "ok"
    assert data["handed_over"] is True
    assert {
        "label": "Salary expectation",
        "reference": "input|id|salary",
        "reason": "no_value",
    } in (data["skipped"])
    assert REAL_SHORT_QUESTION in {item["label"] for item in data["filled"]}
    assert ANSWER not in response.text and SHORT not in response.text
    assert len(rig.driver.fills) == 1


def test_a_driver_stop_is_still_an_answer(rig: Rig) -> None:
    _ready(rig)
    rig.driver.fill_status = DriverStatus.LOGIN_REQUIRED

    response = _prefill(rig)

    assert response.json()["ok"] is True
    data = _outcome(response)
    assert data["status"] == "login_required" and data["handed_over"] is False


@pytest.mark.parametrize(
    ("apply_url", "reason", "board"),
    [
        (None, "no_apply_url", None),
        ("https://www.linkedin.com/jobs/view/42", "job_board", "linkedin.com"),
        ("https://careers.example.com/jobs/42", "not_allowlisted", None),
    ],
)
def test_an_unreadable_form_is_a_conflict(
    rig: Rig, apply_url: str | None, reason: str, board: str | None
) -> None:
    rig.add(apply_url=apply_url)

    response = _prefill(rig)

    body = response.json()
    assert response.status_code == 409 and body["error"]["code"] == "form_not_readable"
    assert body["meta"] == {"reason": reason, "board": board}
    assert rig.driver.fills == [] and rig.snapshots.rows == []


def test_an_unread_form_is_read_first_never_refused_as_not_read(rig: Rig) -> None:
    """Story 9.5: ``form_not_read`` cannot be reached; the press reads the form first, and its
    new questions are drafted before anything is filled."""
    rig.add(apply_url=LEVER_APPLY)
    _adapt(rig)
    rig.driver.fill_status = DriverStatus.OK

    response = _prefill(rig)

    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["result"], data["read"]["stored"]) == ("drafting", True)
    assert data["job_id"] is not None and data["prefill"] is None
    assert len(rig.driver.reads) == 1 and rig.driver.fills == []
    assert rig.snapshots.rows == []


def test_a_changed_form_is_a_conflict(rig: Rig) -> None:
    _ready(rig)
    rig.observed.form_of = lambda key, observed_at: None  # type: ignore[method-assign]

    response = _prefill(rig)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "form_changed"
    assert rig.driver.fills == []


def test_copy_packages_refusals_keep_their_codes(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    rig.client.post("/api/offers/1/form/read")

    not_adapted = _prefill(rig)
    _adapt(rig)
    rig.jobs.start(rig.offers.offers[0].id, 1, force=False)
    running = _prefill(rig)

    assert (not_adapted.status_code, not_adapted.json()["error"]["code"]) == (409, "not_adapted")
    assert (running.status_code, running.json()["error"]["code"]) == (409, "generation_running")
    assert rig.driver.fills == []


def test_the_route_requires_the_client_header_and_a_good_ref(rig: Rig) -> None:
    _ready(rig)

    bare = TestClient(rig.client.app).post(PREFILL.format(n=1))
    malformed = rig.client.post("/api/offers/abc/form/prefill")
    unknown = _prefill(rig, 99)

    assert bare.status_code == 403
    assert malformed.status_code == 422
    assert unknown.status_code == 404
    assert rig.driver.fills == []


def test_the_route_answers_no_get(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    assert rig.client.get(PREFILL.format(n=1)).status_code == 405


def test_the_brief_and_the_detail_name_the_readiness_and_open_nothing(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)

    before = rig.client.get("/api/offers/1/brief").json()["data"]
    _adapt(rig)
    rig.client.post("/api/offers/1/form/read")
    brief = rig.client.get("/api/offers/1/brief").json()["data"]
    detail = rig.client.get("/api/offers/1").json()["data"]
    listed = rig.client.get("/api/offers?all=true").json()["data"]

    assert before["prefill_readiness"] == "not_adapted"
    assert brief["prefill_readiness"] == "ready" and brief["latest_prefill"] is None
    assert detail["prefill_readiness"] == "ready" and detail["latest_prefill"] is None
    assert "prefill_readiness" not in listed[0] and "latest_prefill" not in listed[0]
    assert rig.driver.fills == []
    assert rig.snapshots.rows == []


@pytest.mark.parametrize(
    ("apply_url", "readiness"),
    [
        ("https://www.linkedin.com/jobs/view/42", "form_not_readable"),
        (LEVER_APPLY, "not_adapted"),
    ],
)
def test_the_readiness_reasons(rig: Rig, apply_url: str, readiness: str) -> None:
    rig.add(apply_url=apply_url)
    rig.client.post("/api/offers/1/form/read")

    assert rig.client.get("/api/offers/1/brief").json()["data"]["prefill_readiness"] == readiness
    assert rig.client.get("/api/offers/1").json()["data"]["prefill_readiness"] == readiness


def test_a_running_generation_is_named_on_the_brief(rig: Rig) -> None:
    _ready(rig)
    rig.jobs.start(rig.offers.offers[0].id, 1, force=False)

    brief = rig.client.get("/api/offers/1/brief").json()["data"]

    assert brief["prefill_readiness"] == "generation_running"


def test_after_a_prefill_the_brief_shows_it_and_the_status_is_unchanged(rig: Rig) -> None:
    _ready(rig)
    outcome = _outcome(_prefill(rig))

    brief = rig.client.get("/api/offers/1/brief").json()["data"]
    detail = rig.client.get("/api/offers/1").json()["data"]

    assert brief["latest_prefill"] == outcome
    assert detail["latest_prefill"] == outcome
    assert brief["application"]["status"] == "identified"
    assert brief["application"]["submitted"] is None
    assert rig.transitions.rows == []


def test_a_submitted_application_is_a_conflict_and_named_on_the_brief(rig: Rig) -> None:
    _ready(rig)
    offer_id = rig.offers.offers[0].id
    application = rig.offers.applications[offer_id]
    rig.offers.applications[offer_id] = application.model_copy(
        update={"status": "submitted_manually"}
    )

    response = _prefill(rig)
    brief = rig.client.get("/api/offers/1/brief").json()["data"]
    detail = rig.client.get("/api/offers/1").json()["data"]

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "already_submitted"
    assert brief["prefill_readiness"] == detail["prefill_readiness"] == "already_submitted"
    assert rig.driver.fills == [] and rig.snapshots.rows == []


class _Busy:
    def press(self, ref: object, *, step: object = None) -> object:
        raise PrefillInProgress(1)


class _Unavailable:
    def press(self, ref: object, *, step: object = None) -> object:
        raise StoreUnavailable("the store failed to read")


def test_a_press_while_one_runs_is_a_conflict_and_a_store_failure_a_500() -> None:
    busy = TestClient(create_app(lambda: GREEN, prefill=_Busy(), ttl=0), headers=CLI)  # type: ignore[arg-type]
    down = TestClient(create_app(lambda: GREEN, prefill=_Unavailable(), ttl=0), headers=CLI)  # type: ignore[arg-type]

    refused = busy.post(PREFILL.format(n=1))
    failed = down.post(PREFILL.format(n=1))

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "prefill_in_progress")
    assert (failed.status_code, failed.json()["error"]["code"]) == (500, "store_unavailable")


def test_a_detail_without_the_resolver_reports_no_readiness(rig: Rig) -> None:
    _ready(rig)
    app = create_app(
        lambda: GREEN,
        offers=ManualOfferService(rig.offers),
        prefill_states=rig.prefill_states,
        ttl=0,
    )

    detail = TestClient(app, headers=CLI).get("/api/offers/1").json()["data"]

    assert detail["prefill_readiness"] is None


def test_a_stopped_prefill_carries_its_banner_unreached_and_empty_count_everywhere(
    rig: Rig,
) -> None:
    """Story 6.6: the envelope, the Brief and the detail carry the derived fields."""
    _ready(rig)
    rig.driver.fill_status = DriverStatus.WINDOW_CLOSED

    outcome = _outcome(_prefill(rig))
    brief = rig.client.get("/api/offers/1/brief").json()["data"]["latest_prefill"]
    detail = rig.client.get("/api/offers/1").json()["data"]["latest_prefill"]

    assert outcome["banner"] == FALLBACK_BANNERS[DriverStatus.WINDOW_CLOSED].model_dump(mode="json")
    planned = len(rig.driver.fills[0].entries)
    assert len(outcome["not_attempted"]) == planned
    assert outcome["empty_count"] == planned + len(outcome["skipped"])
    assert outcome["remedy_code"] is None
    assert brief == outcome == detail


ACKNOWLEDGE = "/api/offers/{n}/form/prefill/acknowledge"


def test_after_the_page_acted_a_prefill_waits_for_the_site_check(rig: Rig) -> None:
    """Story 6.6: a second fill after ``page_acted`` could send twice; the user checks first."""
    _ready(rig)
    rig.driver.fill_status = DriverStatus.PAGE_ACTED
    assert _outcome(_prefill(rig))["status"] == "page_acted"
    rig.driver.fill_status = DriverStatus.OK

    refused = _prefill(rig)
    brief = rig.client.get("/api/offers/1/brief").json()["data"]
    detail = rig.client.get("/api/offers/1").json()["data"]

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "check_employer_site"
    assert brief["prefill_readiness"] == detail["prefill_readiness"] == "check_employer_site"
    assert brief["latest_prefill"]["status"] == "page_acted"
    assert len(rig.driver.fills) == 1

    acknowledged = rig.client.post(ACKNOWLEDGE.format(n=1))
    again = rig.client.post(ACKNOWLEDGE.format(n=1))

    assert acknowledged.status_code == 200
    assert acknowledged.json()["data"] == {"acknowledged": True}
    assert again.json()["data"] == {"acknowledged": False}  # nothing pending any more
    brief = rig.client.get("/api/offers/1/brief").json()["data"]
    assert brief["prefill_readiness"] == "ready"
    assert brief["latest_prefill"]["status"] == "page_acted"  # the outcome stays shown
    assert _outcome(_prefill(rig))["status"] == "ok"
    assert len(rig.driver.fills) == 2
    assert [ack[1] for ack in rig.prefills.acknowledgements] == [1]


def test_marking_the_application_sent_ends_the_site_check(rig: Rig) -> None:
    _ready(rig)
    rig.driver.fill_status = DriverStatus.PAGE_ACTED
    _prefill(rig)
    offer_id = rig.offers.offers[0].id
    application = rig.offers.applications[offer_id]
    rig.offers.applications[offer_id] = application.model_copy(
        update={"status": "submitted_manually"}
    )

    brief = rig.client.get("/api/offers/1/brief").json()["data"]

    assert brief["prefill_readiness"] == "already_submitted"
    assert rig.client.post(ACKNOWLEDGE.format(n=1)).json()["data"] == {"acknowledged": False}


def test_the_acknowledgement_needs_the_client_header_and_records_nothing_without_a_stop(
    rig: Rig,
) -> None:
    _ready(rig)
    page = TestClient(rig.client.app, headers={"X-ProPulse-Client": "page"})

    assert page.post(ACKNOWLEDGE.format(n=1)).status_code == 403
    assert rig.client.post(ACKNOWLEDGE.format(n=1)).json()["data"] == {"acknowledged": False}
    assert rig.client.post(ACKNOWLEDGE.format(n=99)).status_code == 404
    assert rig.prefills.acknowledgements == []


class _Broken:
    """A press that answers a result its view refuses: a fill without its outcome."""

    def press(self, ref: object, *, step: object = None) -> PrefillPress:
        return PrefillPress(UUID(int=1), PrefillStep.READ_THEN_FILL, PressResult.FILLED)


def test_a_press_view_failure_is_an_envelope_never_a_bare_500() -> None:
    client = TestClient(create_app(lambda: GREEN, prefill=_Broken(), ttl=0), headers=CLI)  # type: ignore[arg-type]

    response = client.post(PREFILL.format(n=1))

    body = response.json()
    assert response.status_code == 500 and body["ok"] is False
    assert body["error"]["code"] and body["data"] is None


def test_the_press_answers_no_value_and_names_its_drafting_job(rig: Rig) -> None:
    rig.add(apply_url=LEVER_APPLY)
    _adapt(rig)

    data = _prefill(rig).json()["data"]

    assert data["result"] == "drafting" and data["job_id"] is not None
    assert (data["joined"], data["queued_after"]) == (False, False)
    assert all(field["value"] == "" for field in data["read"]["field_list"]["fields"])
    assert "alex@example.com" not in str(data)
