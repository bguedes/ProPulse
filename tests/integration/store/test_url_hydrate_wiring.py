"""Story 8.4c wiring: the composed app reads a pasted apply URL alone, with careers settings."""

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse.adapters.store import StoreOffers, StoreSessions, run_migrations
from propulse.api import app as app_module
from propulse.composition import Services, wire_services
from propulse.config.careers import load_careers_config
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.domain.adaptation import is_hydrated
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.resolution import (
    REGISTRY,
    THALES_DESCRIPTION,
    THALES_PAGE,
    THALES_POSTING,
    FakeFetcher,
)
from tests.fixtures.scoring import output
from tests.unit.adapters.careers.readers import FakeRun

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
    make_engine: Callable[..., Engine], tmp_path: Path, *, careers: bool
) -> tuple[Services, StoreSessions, FakeFetcher, Offer]:
    """Services over a store holding one digest Thales offer, with or without careers."""
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    fetcher = FakeFetcher(FakeRun(pages={THALES_POSTING: THALES_PAGE}))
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
        employers=REGISTRY,
        careers=load_careers_config() if careers else None,
        careers_fetcher=fetcher if careers else None,
    )
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="We build RAG platforms.",
    )
    offer = StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer
    return services, sessions, fetcher, offer


def test_a_registry_url_alone_drives_the_offer(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, sessions, fetcher, offer = _composed(make_engine, tmp_path, careers=True)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        response = client.post(
            f"/api/offers/{offer.display_no}/hydrate",
            json={"text": "", "apply_url": THALES_POSTING},
        )

    assert response.status_code == 200
    assert response.json()["data"]["offer"]["hydration"] == "driven"
    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert (stored.hydration, stored.description) == ("driven", THALES_DESCRIPTION)
    assert stored.apply_url == THALES_POSTING
    assert is_hydrated(stored)
    assert len(fetcher.keys) == 1
    assert fetcher.script.reads == [THALES_POSTING]


def test_without_careers_settings_a_url_alone_is_invalid_input(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, sessions, fetcher, offer = _composed(make_engine, tmp_path, careers=False)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        response = client.post(
            f"/api/offers/{offer.display_no}/hydrate",
            json={"text": "", "apply_url": THALES_POSTING},
        )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert error["message"].startswith("text: ")
    assert StoreOffers(sessions).get(offer.id) == offer
    assert fetcher.keys == []
