"""Stories 6.5 and 9.5 wiring: the composed app routes the press (a read, then the fill) and
shows its readiness, its step and its outcome; no window opens but on the press."""

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse import composition
from propulse.adapters.store import StoreApplications, StoreOffers, StorePrefills, StoreSessions
from propulse.domain.driver import DriverStatus, FilledControl, FilledKind
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.prefill import PlanSkip, PrefillOutcome, SkippedField
from propulse.pipeline.form_driving import FormDriving
from propulse.pipeline.prefill import PrefillStates
from propulse.pipeline.prefill_flow import LockedReading, PrefillFlow
from tests.fixtures.observed import RecordingDriver
from tests.integration.store.test_observed_forms_wiring import (
    GREEN,
    _composed,
    _store_a_read,
    _test_host,  # noqa: F401 - the autouse fixture that lets TestClient's host through
)

APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}


@pytest.mark.parametrize("read", [False, True])
def test_the_prefill_route_is_wired_and_refuses_with_a_conflict(
    make_engine: Callable[..., Engine], tmp_path: Path, read: bool
) -> None:
    services, sessions, offer = _composed(make_engine, tmp_path)
    if read:
        _store_a_read(sessions, offer)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        response = client.post(f"/api/offers/{offer.display_no}/form/prefill")
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]

    # No package and no companion here: the press is refused before anything opens, with a
    # closed conflict, never a 404, and touches no network. Read or not: story 9.5 never
    # answers form_not_read, since the press reads the form first.
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "not_adapted"
    assert detail["prefill_readiness"] == "not_adapted"


def test_a_stored_outcome_reaches_the_brief_and_the_detail(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, sessions, offer = _composed(make_engine, tmp_path)
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    outcome = PrefillOutcome(
        application_id=application.id,
        package_version=1,
        status=DriverStatus.OK,
        filled=(FilledControl(reference="input|id|email", label="Email", kind=FilledKind.TEXT),),
        skipped=(SkippedField(label="Salary", reference="input|id|s", reason=PlanSkip.NO_VALUE),),
        handed_over=True,
        at="2026-10-05T08:00:00.000Z",
    )
    StorePrefills(sessions).add(outcome, offer_id=offer.id)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        brief = client.get(f"/api/offers/{offer.display_no}/brief").json()["data"]

    shown = outcome.model_dump(mode="json")
    assert detail["latest_prefill"] == shown
    assert brief["latest_prefill"] == shown
    assert brief["prefill_readiness"] == detail["prefill_readiness"]


OTHER_APPLY = "https://jobs.lever.co/example/9f8e-77d6/apply"


def test_the_press_is_wired_over_the_read_the_fill_the_states_and_the_drafting(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    """The ``wire_services`` test: one flow, built over the composed services."""
    services, _, offer = _composed(make_engine, tmp_path)

    flow = services.prefill
    assert isinstance(flow, PrefillFlow)
    assert isinstance(services.form_reader, LockedReading)
    assert services.form_reader._flow is flow  # Relire takes the press's lock
    assert flow._lists is services.field_lists
    assert flow._needs_drafting.__self__ is services.package  # type: ignore[attr-defined]
    states = flow._state.__self__  # type: ignore[attr-defined]
    assert isinstance(states, PrefillStates) and states is services.prefill_states
    assert states._latest_draft is not None
    assert states._complete is not None
    assert flow._prefill._lists is services.field_lists

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        brief = client.get(f"/api/offers/{offer.display_no}/brief").json()["data"]
        bad = client.post(f"/api/offers/{offer.display_no}/form/prefill?step=both")

    assert brief["prefill_step"] == "read_then_fill" and brief["prefill_review"] is None
    assert bad.status_code == 422


def test_no_window_opens_on_select_open_generate_or_another_offers_read(
    make_engine: Callable[..., Engine], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AD-30 as amended: a window opens only on the user's click on the press."""
    driver = RecordingDriver()
    monkeypatch.setattr(composition, "wire_form_driving", lambda settings: FormDriving(driver))
    services, sessions, offer = _composed(make_engine, tmp_path)
    other = _other_offer(sessions)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        client.get("/api/offers?all=true")
        client.get(f"/api/offers/{offer.display_no}")
        client.get(f"/api/offers/{offer.display_no}/brief")
        client.post(f"/api/offers/{offer.display_no}/generate")
        client.get(f"/api/offers/{offer.display_no}/brief")
        assert driver.reads == [] and driver.fills == []
        read = client.post(f"/api/offers/{other.display_no}/form/read").json()["data"]
        client.get(f"/api/offers/{offer.display_no}/brief")

    assert read["status"] == "ok" and read["stored"] is True
    assert [request.url for request in driver.reads] == [OTHER_APPLY]  # the other Offer's only
    assert driver.fills == []


def _other_offer(sessions: StoreSessions) -> Offer:
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id=OTHER_APPLY,
        title="Data architect",
        company="Other",
        location="Paris",
        listing_url=OTHER_APPLY,
        snippet="We build data platforms.",
    )
    store = StoreOffers(sessions)
    added = store.add(raw, hydration="snippet_only", description=None).offer
    hydrated = store.hydrate(
        added.id, description="We build data platforms.", apply_url=OTHER_APPLY, hydration="pasted"
    )
    assert hydrated is not None
    return hydrated.offer
