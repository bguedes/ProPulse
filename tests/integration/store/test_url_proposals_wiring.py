"""Story 8.6b's production wiring: a pasted URL proposes its employer, declared and read.

The composed services (``wire_services``) over the encrypted store and a scripted careers run:
a URL pasted alone on an undeclared host is refused as undeclared with nothing sent, its
proposal answers 200, "Déclarer et lire" declares the entry and leaves the Offer ``driven``, a
later paste on that host records the sitemaps found since, and a pasted public Lever URL for an
undeclared company stores a ``pasted_url`` proposal of its board.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse.adapters.store import (
    StoreEmployerRegistry,
    StoreOffers,
    StoreSessions,
    run_migrations,
)
from propulse.api import app as app_module
from propulse.composition import Services, wire_services
from propulse.config.careers import load_careers_config
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.config.watcher import load_watcher_config
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.registry_proposals import ProbeOutcome, Provenance
from propulse.domain.url_proposals import PASTED_URL
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.resolution import REGISTRY
from tests.fixtures.scoring import output
from tests.unit.adapters.careers.captured import CAPTURED
from tests.unit.adapters.careers.readers import FIXTURES, FakeRun

BUDGET_S = 30.0
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
HOST = "jobs.totalenergies.com"
URL = f"https://{HOST}/fr_FR/careers/JobDetail/Architecte-Solution/71234"
URL_2 = f"https://{HOST}/fr_FR/careers/JobDetail/Data-Architect/71299"
SITEMAP = f"https://{HOST}/sitemap_jobs.xml"
POSTING_ID = "c94ba45c-ea6f-cfae-d4c0-769f8a002651"
LEVER_URL = f"https://jobs.lever.co/adventureworks/{POSTING_ID}"
LEVER_API = f"https://api.lever.co/v0/postings/adventureworks/{POSTING_ID}"


@pytest.fixture(autouse=True)
def _test_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "TEST_HOSTS", ("testserver",))


class Fetcher:
    """A careers fetcher over one scripted run; it records the runs opened."""

    def __init__(self) -> None:
        page = (FIXTURES / "postings" / "phenom_job.html").read_bytes()
        self.script = FakeRun(
            pages={
                URL: page,
                URL_2: page,
                LEVER_API: (CAPTURED / "lever_posting.json").read_bytes(),
            },
            sitemaps={HOST: ()},
        )
        self.keys: list[str] = []

    def permitted_hosts(self) -> frozenset[str]:
        return REGISTRY.permitted_hosts

    @contextmanager
    def run(self, run_key: str) -> Iterator[FakeRun]:
        self.keys.append(run_key)
        yield self.script


def _offer(sessions: StoreSessions, native: str, company: str, title: str) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=native,
        title=title,
        company=company,
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native}",
        snippet=f"{title} · {company} · Paris",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


def _composed(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> tuple[Services, Fetcher, StoreSessions]:
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    fetcher = Fetcher()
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
        watcher=load_watcher_config(),
        employers=REGISTRY,
        careers=load_careers_config(),
        careers_fetcher=fetcher,
    )
    return services, fetcher, sessions


def test_a_pasted_url_is_proposed_declared_read_and_its_sitemaps_recorded(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, fetcher, sessions = _composed(make_engine, tmp_path)
    offer = _offer(sessions, "801", "TotalEnergies", "Architecte Solution")
    later = _offer(sessions, "802", "TotalEnergies", "Data Architect")
    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        refused = client.post(f"/api/offers/{offer.display_no}/hydrate", json={"apply_url": URL})
        assert refused.json()["error"]["code"] == "apply_url_undeclared"
        assert fetcher.keys == []  # nothing reached the host

        preview = client.post(
            "/api/employers/url-proposal/preview", json={"offer": offer.display_no, "url": URL}
        )
        assert preview.status_code == 200
        assert (preview.json()["data"]["kind"], preview.json()["data"]["host"]) == ("generic", HOST)
        assert fetcher.keys == []

        accepted = client.post(
            "/api/employers/url-proposal/accept", json={"offer": offer.display_no, "url": URL}
        )
        data = accepted.json()["data"]
        assert (accepted.status_code, data["confirmed"], data["degraded"]) == (200, True, True)
        assert data["cause"] == "no_sitemap_in_robots"
        assert StoreOffers(sessions).get(offer.id).hydration == "driven"  # type: ignore[union-attr]

        fetcher.script.sitemaps[HOST] = (SITEMAP,)
        later_read = client.post(
            f"/api/offers/{later.display_no}/hydrate", json={"apply_url": URL_2}
        )
        assert later_read.status_code == 200

    store = StoreEmployerRegistry(sessions)
    (declaration,) = store.declarations()
    assert declaration.provenance is Provenance.URL
    assert store.entry_sitemaps() == {declaration.id: (SITEMAP,)}
    assert fetcher.script.robots_asked == [HOST, HOST]


def test_a_pasted_lever_url_for_an_undeclared_company_stores_a_board_proposal(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, fetcher, sessions = _composed(make_engine, tmp_path)
    offer = _offer(sessions, "901", "Adventure Works", "Delivery Lead")
    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        read = client.post(f"/api/offers/{offer.display_no}/hydrate", json={"apply_url": LEVER_URL})
        assert read.json()["data"]["offer"]["hydration"] == "driven"
        (proposal,) = client.get("/api/employers/proposals").json()["data"]["proposals"]

    assert (proposal["employer"], proposal["provenance"]) == ("Adventure Works", "url")
    (probe,) = StoreEmployerRegistry(sessions).probes()
    assert (probe.outcome, probe.cause, probe.slug) == (
        ProbeOutcome.PROPOSED,
        PASTED_URL,
        "adventureworks",
    )
    assert fetcher.script.reads == [LEVER_API]  # the proposal sent nothing more
