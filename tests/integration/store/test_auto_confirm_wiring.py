"""Story 9.3 wiring: a clear match confirms itself automatically; the Brief can take it back."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse import observability
from propulse.adapters.store import (
    StoreCriteria,
    StoreInputs,
    StoreOffers,
    StorePostingMatches,
    StoreSessions,
    run_migrations,
)
from propulse.adapters.store.applications import StoreApplications
from propulse.api import app as app_module
from propulse.composition import Services, wire_services
from propulse.config.careers import load_careers_config
from propulse.config.models import load_model_config
from propulse.config.settings import Settings
from propulse.domain.applications import ApplicationStatus
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.inputs import NewInputVersion
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.posting_match import Decision, MatchReason
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from tests.fixtures.cv.fakes import FakeGateway, RecordingSink
from tests.fixtures.resolution import FakeFetcher
from tests.fixtures.scoring import CRITERIA, cv_version, output
from tests.unit.adapters.careers.readers import FIXTURES, FakeRun

BUDGET_S = 30.0
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
ACME = Employer(name="Acme", aliases=("Acme",), kind=AtsKind.GREENHOUSE, board="acme")
BOARD = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
POSTING_API = f"{BOARD}/4012345"
POSTING_URL = "https://boards.greenhouse.io/acme/jobs/4012345"
POSTING_TEXT = "Acme builds GenAI platforms."
"""A fragment of the fixture posting's description: never in an audit entry."""


@pytest.fixture(autouse=True)
def _test_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let ``TestClient``'s host through, as the unit tests' conftest does."""
    monkeypatch.setattr(app_module, "TEST_HOSTS", ("testserver",))


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _resolved(
    make_engine: Callable[..., Engine], tmp_path: Path, *, auto_confirm: bool = True
) -> tuple[Services, StoreSessions, FakeFetcher, Offer]:
    """Services over a store holding one Acme offer, scored and resolved."""
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    StoreCriteria(sessions).add(CRITERIA)
    StoreInputs(sessions).add_version(
        NewInputVersion(**cv_version().model_dump(exclude={"version", "imported_at"}))
    )
    fetcher = FakeFetcher(
        FakeRun(
            pages={
                BOARD: (FIXTURES / "greenhouse_jobs.json").read_bytes(),
                POSTING_API: (FIXTURES / "postings" / "greenhouse_job.json").read_bytes(),
            }
        )
    )
    careers = load_careers_config().model_copy(update={"auto_confirm": auto_confirm})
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
        employers=EmployerRegistry((ACME,)),
        careers=careers,
        careers_fetcher=fetcher,
    )
    raw = RawOffer(
        source="linkedin",
        native_id="9393",
        title="Senior Solutions Architect - GenAI",
        company="Acme",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/9393",
        snippet="Acme builds platforms with Python and Docker for its clients.",
    )
    offer = StoreOffers(sessions).add(raw, hydration="snippet_only", description=None).offer
    resolver = services.resolver
    assert resolver is not None
    services.worker.enqueue(offer)
    services.worker.run_pending()
    resolver.run_pending()
    return services, sessions, fetcher, offer


def test_a_clear_match_drives_the_offer_with_no_click(
    make_engine: Callable[..., Engine], tmp_path: Path, sink: RecordingSink
) -> None:
    services, sessions, fetcher, offer = _resolved(make_engine, tmp_path)

    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert stored.hydration == "driven"
    assert POSTING_TEXT in (stored.description or "")
    assert stored.apply_url == POSTING_URL
    [decision] = StorePostingMatches(sessions).for_offer(offer.id)
    assert (decision.decision, decision.actor, decision.reason) == (
        Decision.CONFIRMED,
        "system",
        MatchReason.CLEAR_MATCH,
    )
    assert fetcher.script.reads == [BOARD, POSTING_API]  # the GET-only reads, nothing more
    assert services.worker.pending() == 1  # handed over to be scored again
    [decided] = sink.by_event("offer.posting_match_decided")
    assert {key: decided.payload[key] for key in ("similarity", "margin", "location")} == {
        "similarity": 1000,
        "margin": None,
        "location": "compatible",
    }
    assert POSTING_TEXT not in sink.dumps()


def test_the_list_tags_it_and_the_brief_names_the_posting(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, _, fetcher, offer = _resolved(make_engine, tmp_path)
    reads = len(fetcher.script.reads)

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        listed = client.get("/api/offers").json()["data"]
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]

    assert [(row["hydration"], row["auto_confirmed"]) for row in listed] == [("driven", True)]
    assert "auto_match" not in listed[0]
    assert detail["auto_confirmed"] is True
    match = detail["auto_match"]
    assert (match["host"], match["title"], match["location"], match["url"]) == (
        "boards.greenhouse.io",
        "Senior Solutions Architect, GenAI",
        "Paris, France",
        POSTING_URL,
    )
    assert match["rejectable"] is True
    assert detail["posting_match"] is None
    assert len(fetcher.script.reads) == reads  # no GET fetches anything


def test_ce_n_est_pas_elle_takes_it_back_through_the_reject_route(
    make_engine: Callable[..., Engine], tmp_path: Path, sink: RecordingSink
) -> None:
    services, sessions, _, offer = _resolved(make_engine, tmp_path)
    services.worker.run_pending()  # the posting's text is scored

    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
        assert detail["score"] == 90
        rejected = client.post(
            f"/api/offers/{offer.display_no}/posting-match/reject",
            json={"read_id": detail["auto_match"]["read_id"], "kind": "auto_confirmed"},
        )
        listed = client.get("/api/offers").json()["data"]
        package = client.post(
            f"/api/offers/{offer.display_no}/package",
            headers={"X-ProPulse-Client": "cli"},
        )

    assert rejected.status_code == 200
    data = rejected.json()["data"]
    assert (data["hydration"], data["auto_confirmed"], data["auto_match"]) == (
        "snippet_only",
        False,
        None,
    )
    assert [(row["hydration"], row["auto_confirmed"]) for row in listed] == [
        ("snippet_only", False)
    ]
    assert "score" not in listed[0]  # the Score of the posting's text no longer shows
    assert data["generation_readiness"]["state"] != "ready"
    assert services.worker.pending() == 1  # scored again on its snippet
    application = StoreApplications(sessions).for_offer(offer.id)
    assert application is not None
    assert application.status is ApplicationStatus.IDENTIFIED
    reverted = [e for e in sink.by_event("offer.hydration_reverted")]
    assert [e.payload["application_status"] for e in reverted] == ["identified"]
    assert POSTING_TEXT not in sink.dumps()
    assert package.status_code == 409
    assert package.json()["error"]["code"] == "offer_not_hydrated"  # nothing can be copied
    reasons = [(d.decision, d.reason) for d in StorePostingMatches(sessions).for_offer(offer.id)]
    assert reasons == [
        (Decision.CONFIRMED, MatchReason.CLEAR_MATCH),
        (Decision.REJECTED, MatchReason.OVERRIDES_CLEAR_MATCH),
    ]


def test_with_auto_confirm_off_the_match_waits_for_the_user(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    services, sessions, _, offer = _resolved(make_engine, tmp_path, auto_confirm=False)

    stored = StoreOffers(sessions).get(offer.id)
    assert stored is not None
    assert stored.hydration == "snippet_only"
    assert StorePostingMatches(sessions).for_offer(offer.id) == ()
    with TestClient(services.app(lambda: GREEN), headers=APP) as client:
        detail = client.get(f"/api/offers/{offer.display_no}").json()["data"]
    assert (detail["hydration"], detail["auto_confirmed"]) == ("fetched", False)
