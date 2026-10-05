"""Story 6.4 wiring: the composed app resolves every field list through the stored reads."""

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse.adapters.store import StoreObservedForms, StoreOffers, StoreSessions, run_migrations
from propulse.api import app as app_module
from propulse.composition import Services, wire_services
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.domain.answers import open_questions
from propulse.domain.form_keys import form_key
from propulse.domain.observed_fields import observed_target
from propulse.domain.offers import MANUAL_SOURCE, Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.observed import LEVER_APPLY, REAL_QUESTION, observed_form
from tests.fixtures.scoring import output

BUDGET_S = 30.0
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)


@pytest.fixture(autouse=True)
def _test_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let ``TestClient``'s host through, as the unit tests' conftest does."""
    monkeypatch.setattr(app_module, "TEST_HOSTS", ("testserver",))


def _composed(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> tuple[Services, StoreSessions, Offer]:
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    services = wire_services(
        Settings(data_dir=tmp_path, score_threshold=70),
        sessions,
        FakeGateway(output(score=90)),
        load_model_config(),
        cv_budget_s=BUDGET_S,
        score_budget_s=BUDGET_S,
        adapt_budget_s=BUDGET_S,
        extract_budget_s=BUDGET_S,
        answer_budget_s=BUDGET_S,
    )
    raw = RawOffer(
        source=MANUAL_SOURCE,
        native_id=LEVER_APPLY,
        title="Architect",
        company="Example",
        location="Paris",
        listing_url=LEVER_APPLY,
        snippet="We build RAG platforms.",
    )
    store = StoreOffers(sessions)
    added = store.add(raw, hydration="snippet_only", description=None).offer
    hydrated = store.hydrate(
        added.id, description="We build RAG platforms.", apply_url=LEVER_APPLY, hydration="pasted"
    )
    assert hydrated is not None
    offer = hydrated.offer
    return services, sessions, offer


def _store_a_read(sessions: StoreSessions, offer: Offer) -> None:
    key = form_key(LEVER_APPLY)
    assert key is not None
    form = observed_form()
    target = observed_target(form, key.ats, "2026-10-05T08:00:00.000Z")
    StoreObservedForms(sessions).add(key, offer_id=offer.id, target=target, form=form)


def test_a_stored_read_reaches_the_detail_the_brief_and_the_drafter(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, sessions, offer = _composed(make_engine, tmp_path)
    assert offer.apply_url == LEVER_APPLY
    lists = services.field_lists
    assert lists is not None
    drafter = services.package._answers_cache_key.__self__  # type: ignore[attr-defined]
    before = open_questions(drafter._lists.current(offer))

    _store_a_read(sessions, offer)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        brief = client.get(f"/api/offers/{offer.display_no}/brief").json()["data"]
    assert detail["field_list"]["source"] == "observed"
    assert brief["field_list"]["source"] == "observed"
    assert REAL_QUESTION in [field["label"] for field in brief["field_list"]["fields"]]
    after = open_questions(drafter._lists.current(offer))
    assert drafter._lists is lists
    assert before != after  # the answers stage's key hashes these questions
    assert [question.label for question in after][0] == REAL_QUESTION


def test_the_read_route_is_wired(make_engine: Callable[..., Engine], tmp_path: Path) -> None:
    services, _, offer = _composed(make_engine, tmp_path)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        body = client.post(f"/api/offers/{offer.display_no}/form/read").json()

    # No companion is configured here: the read is routed, refused by the client as
    # unavailable, and stores nothing; no network is touched.
    assert body["ok"] is True
    assert (body["data"]["status"], body["data"]["stored"]) == ("driver_unavailable", False)
    assert body["data"]["field_list"]["source"] == "anticipated"
