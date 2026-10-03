"""Story 8.4b wiring: a resolved Thales offer, shown ``fetched``, confirmed in the app."""

from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse.adapters.store import (
    StoreCriteria,
    StoreInputs,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.api import app as app_module
from propulse.composition import Services, wire_services
from propulse.config.careers import load_careers_config
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.domain.adaptation import is_hydrated
from propulse.domain.inputs import NewInputVersion
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.resolution import (
    REGISTRY,
    THALES_APPLY,
    THALES_DESCRIPTION,
    FakeFetcher,
    thales_run,
)
from tests.fixtures.scoring import CRITERIA, cv_version, output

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


def _resolved(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> tuple[Services, StoreSessions, FakeFetcher, Offer]:
    """Services over a store holding one Thales offer, scored, resolved and its posting read."""
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    StoreCriteria(sessions).add(CRITERIA)
    StoreInputs(sessions).add_version(
        NewInputVersion(**cv_version().model_dump(exclude={"version", "imported_at"}))
    )
    fetcher = FakeFetcher(thales_run())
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
        careers=load_careers_config(),
        careers_fetcher=fetcher,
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
    resolver = services.resolver
    assert resolver is not None
    services.worker.enqueue(offer)
    services.worker.run_pending()
    resolver.run_pending()
    return services, sessions, fetcher, offer


def test_no_get_fetches_anything(make_engine: Callable[..., Engine], tmp_path: Path) -> None:
    services, _, fetcher, offer = _resolved(make_engine, tmp_path)
    keys, reads = len(fetcher.keys), len(fetcher.script.reads)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        listed = client.get("/api/offers").json()["data"]
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        brief = client.get(f"/api/offers/{offer.display_no}/brief")

    assert [row["hydration"] for row in listed] == ["fetched"]
    assert "posting_match" not in listed[0]
    assert detail["hydration"] == "fetched"
    assert detail["posting_match"]["host"] == "careers.thalesgroup.com"
    assert brief.status_code == 200
    assert (len(fetcher.keys), len(fetcher.script.reads)) == (keys, reads)  # zero requests


def test_confirming_in_the_app_drives_the_offer_with_no_paste(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, sessions, fetcher, offer = _resolved(make_engine, tmp_path)
    keys = len(fetcher.keys)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        confirmed = client.post(
            f"/api/offers/{offer.display_no}/posting-match/confirm",
            json={"read_id": detail["posting_match"]["read_id"]},
        )
        listed = client.get("/api/offers").json()["data"]

    assert confirmed.status_code == 200
    data = confirmed.json()["data"]
    assert data["previous_hydration"] == "snippet_only"
    assert data["application_created"] is True
    assert data["offer"]["hydration"] == "driven"
    assert data["offer"]["posting_match"] is None
    assert [row["hydration"] for row in listed] == ["driven"]  # the rail's pill is gone
    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert (stored.description, stored.apply_url) == (THALES_DESCRIPTION, THALES_APPLY)
    assert is_hydrated(stored)  # generation is allowed
    assert len(fetcher.keys) == keys
    assert services.worker.pending() == 1  # handed over to be scored again
