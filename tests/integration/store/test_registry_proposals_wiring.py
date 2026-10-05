"""Story 8.6a's production wiring: probed after a sweep, proposed, declared in one click, read.

The composed services over the encrypted store and a scripted careers run answering the captured
Lever board and posting of the fictitious Adventure Works: the resolver's sweep succeeds, the
idle probe proposes the board, accepting it from the morning list declares it, queues that
employer's offers and the resolver then resolves them; accepting it from the Brief reads that
offer's posting and stores it ``driven``; and an accepted employer's degraded board is listed by
the Watcher until it is revoked.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from propulse.adapters.store import (
    StoreCareersHealth,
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
from propulse.domain.careers import HealthObservation, HealthSource, HealthStatus
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from tests.fixtures.cv.fakes import FakeGateway
from tests.fixtures.resolution import REGISTRY
from tests.fixtures.scoring import output
from tests.unit.adapters.careers.captured import CAPTURED
from tests.unit.adapters.careers.readers import FakeRun

BUDGET_S = 30.0
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
POSTING_ID = "c94ba45c-ea6f-cfae-d4c0-769f8a002651"
LIST_URL = "https://api.lever.co/v0/postings/adventureworks?mode=json"
POSTING_URL = f"https://api.lever.co/v0/postings/adventureworks/{POSTING_ID}"
APPLY_URL = f"https://jobs.lever.co/adventureworks/{POSTING_ID}/apply"


@pytest.fixture(autouse=True)
def _test_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "TEST_HOSTS", ("testserver",))


class Fetcher:
    """A careers fetcher over one scripted run of the captured Lever answers."""

    def __init__(self) -> None:
        self.script = FakeRun(
            pages={
                LIST_URL: (CAPTURED / "lever_board.json").read_bytes(),
                POSTING_URL: (CAPTURED / "lever_posting.json").read_bytes(),
            }
        )
        self.keys: list[str] = []

    def permitted_hosts(self) -> frozenset[str]:
        return REGISTRY.permitted_hosts

    @contextmanager
    def run(self, run_key: str) -> Iterator[FakeRun]:
        self.keys.append(run_key)
        yield self.script


def _offer(sessions: StoreSessions, native: str, title: str, location: str) -> Offer:
    raw = RawOffer(
        source="linkedin",
        native_id=native,
        title=title,
        company="Adventure Works",
        location=location,
        listing_url=f"https://www.linkedin.com/jobs/view/{native}",
        snippet=f"{title} · Adventure Works · {location}",
    )
    return StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer


def _composed(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> tuple[Services, Offer, Engine, StoreSessions]:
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
        watcher=load_watcher_config(),
        employers=REGISTRY,
        careers=load_careers_config(),
        careers_fetcher=Fetcher(),
    )
    offer = _offer(sessions, "777", "Delivery Lead", "Brussels")
    _offer(sessions, "778", "Backend Engineer", "Lyon")  # a second match: Lever names no board
    return services, offer, engine, sessions


def _probed(services: Services) -> TestClient:
    resolver = services.resolver
    assert resolver is not None
    assert services.registry_proposals is not None
    assert resolver.probe_if_due(background=False) is False  # never before a sweep
    resolver.enqueue_due()  # the sweep succeeds: nothing declared is due
    assert resolver.probe_if_due(background=False) is True
    return TestClient(services.app(lambda: GREEN), headers=APP)


def _attempts(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT employer FROM resolution_attempts"))
        return [row[0] for row in rows]


def test_a_proposal_declared_from_the_morning_list_is_resolved_by_the_next_drain(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, offer, engine, _ = _composed(make_engine, tmp_path)
    with _probed(services) as client:
        (proposal,) = client.get("/api/employers/proposals").json()["data"]["proposals"]
        assert proposal["board_url"] == "https://jobs.lever.co/adventureworks"
        assert proposal["match"]["offer_id"] == str(offer.id)

        accepted = client.post(f"/api/employers/proposals/{proposal['id']}/accept", json={})

        data = accepted.json()["data"]
        assert data["queued"] == 2  # that employer's two thin offers, at once
        assert data["confirmed"] is False
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        assert detail["hydration"] == "snippet_only"  # no match confirmed from the list

    resolver = services.resolver
    assert resolver is not None
    assert resolver.run_pending() == 2
    assert _attempts(engine) == ["Adventure Works", "Adventure Works"]


def test_accepting_from_the_brief_reads_that_offers_posting_and_drives_it(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, offer, _, _ = _composed(make_engine, tmp_path)
    with _probed(services) as client:
        (proposal,) = client.get("/api/employers/proposals").json()["data"]["proposals"]

        accepted = client.post(
            f"/api/employers/proposals/{proposal['id']}/accept",
            json={"offer": offer.display_no},
        )

        assert accepted.json()["data"]["confirmed"] is True
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        assert detail["hydration"] == "driven"
        assert detail["apply_url"] == APPLY_URL
        assert detail["description"]


def test_an_accepted_employers_degraded_board_is_listed_until_revoked(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, _, _, sessions = _composed(make_engine, tmp_path)
    discover = services.discover
    assert discover is not None
    StoreCareersHealth(sessions).add(
        HealthObservation(
            "Adventure Works", HealthSource.BOARD, HealthStatus.DEGRADED, "wrong_shape", "d" * 16
        )
    )
    assert list(discover.state().careers_degraded) == []  # not declared: never reported

    with _probed(services) as client:
        (proposal,) = client.get("/api/employers/proposals").json()["data"]["proposals"]
        entry_id = client.post(f"/api/employers/proposals/{proposal['id']}/accept", json={}).json()[
            "data"
        ]["entry_id"]
        listed = discover.state().careers_degraded
        assert [(e.employer, str(e.source)) for e in listed] == [("Adventure Works", "board")]

        client.post(f"/api/employers/entries/{entry_id}/revoke")

        assert list(discover.state().careers_degraded) == []
