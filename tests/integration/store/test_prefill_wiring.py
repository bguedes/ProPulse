"""Story 6.5 wiring: the composed app routes the pre-fill and shows its readiness and outcome."""

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse.adapters.store import StoreApplications, StorePrefills
from propulse.domain.driver import DriverStatus, FilledControl, FilledKind
from propulse.domain.prefill import PlanSkip, PrefillOutcome, SkippedField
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

    # No adapted CV and no companion here: the route answers a closed conflict, never a 404,
    # and touches no network.
    assert response.status_code == 409
    # Read but unscored: Copy Package's own refusal, unchanged.
    assert response.json()["error"]["code"] == ("offer_not_scored" if read else "form_not_read")
    assert detail["prefill_readiness"] == ("not_adapted" if read else "form_not_read")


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
