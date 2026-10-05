"""Story 9.3: the API's auto-confirmed flag, its posting, and ``Ce n'est pas elle``."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.domain.applications import ApplicationStatus
from propulse.domain.clear_match import ClearMatchRule
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer
from propulse.domain.postings import StoredPostingRead, read_ok
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.resolution import Candidate, NewResolutionAttempt, ResolutionStatus
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.posting_match import PostingMatches
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import (
    REGISTRY,
    FakeFetcher,
    MemoryPostingMatches,
    MemoryPostingReads,
    MemoryResolutions,
)

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
URL = "https://careers.thalesgroup.com/fr/fr/job/R1/Architecte-IA"
KEY = "a" * 16
TEXT = "PROPULSE-AUTO-API-71d0: Thales designs retrieval platforms with Python and Docker."
REJECT = "/api/offers/1/posting-match/reject"


class Rig:
    """An app over memory stores: digest Offer #1, its clear match confirmed by itself."""

    def __init__(self) -> None:
        self.offers = MemoryOffers()
        offer = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id="4242",
                title="Architecte IA H/F",
                company="Thales",
                location="Paris",
                listing_url="https://www.linkedin.com/jobs/view/4242",
                snippet="Thales designs retrieval platforms using Python.",
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        self.offer_id = offer.id
        resolutions = MemoryResolutions()
        resolutions.add_attempt(
            NewResolutionAttempt(
                offer.id, KEY, "0" * 16, "Thales", ResolutionStatus.CANDIDATES_FOUND, None, 1
            ),
            (Candidate(1, "Architecte IA", "Paris", URL, 1000),),
        )
        reads = MemoryPostingReads()
        self.read: StoredPostingRead = reads.add(
            offer.id, KEY, 1, read_ok(URL, TEXT, f"{URL}/apply")
        )
        self.manual = ManualOfferService(self.offers)
        self.service = PostingMatches(
            self.manual.get,
            self.offers,
            resolutions,
            reads,
            MemoryPostingMatches(),
            registry=REGISTRY,
            fetcher=FakeFetcher(),
            read_rank=lambda run, employer, attempt, rank: None,
            rule=ClearMatchRule(),
            application=self.offers.applications.get,
        )
        assert self.service.auto_confirm(offer) is True
        self.app = create_app(
            lambda: GREEN, offers=self.manual, posting_matches=self.service, ttl=0
        )

    def submit(self) -> None:
        application = self.offers.applications[self.offer_id]
        self.offers.applications[self.offer_id] = application.model_copy(
            update={"status": ApplicationStatus.SUBMITTED_MANUALLY}
        )


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def rig() -> Rig:
    return Rig()


@pytest.fixture
def client(rig: Rig) -> Iterator[TestClient]:
    with TestClient(rig.app, headers=APP) as test_client:
        yield test_client


def test_the_list_flags_it_and_the_detail_names_its_posting(client: TestClient, rig: Rig) -> None:
    [row] = client.get("/api/offers").json()["data"]
    detail = client.get("/api/offers/1").json()["data"]

    assert (row["hydration"], row["auto_confirmed"]) == ("driven", True)
    assert "auto_match" not in row
    assert detail["auto_confirmed"] is True
    assert detail["auto_match"] == {
        "read_id": str(rig.read.id),
        "host": "careers.thalesgroup.com",
        "title": "Architecte IA",
        "location": "Paris",
        "rank": 1,
        "url": URL,
        "rejectable": True,
    }


def test_rejecting_it_answers_the_offer_back_to_its_snippet(
    client: TestClient, rig: Rig, sink: RecordingSink
) -> None:
    answered = client.post(REJECT, json={"read_id": str(rig.read.id), "kind": "auto_confirmed"})

    assert answered.status_code == 200
    data = answered.json()["data"]
    assert (data["hydration"], data["auto_confirmed"], data["auto_match"]) == (
        "snippet_only",
        False,
        None,
    )
    assert data["description"] is None
    assert "PROPULSE-AUTO-API-71d0" not in sink.dumps()


def test_a_submitted_offer_keeps_its_posting_and_refuses_the_rejection(
    client: TestClient, rig: Rig
) -> None:
    rig.submit()

    detail = client.get("/api/offers/1").json()["data"]
    refused = client.post(REJECT, json={"read_id": str(rig.read.id), "kind": "auto_confirmed"})

    assert detail["auto_match"]["rejectable"] is False
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "application_submitted"
    assert client.get("/api/offers/1").json()["data"]["hydration"] == "driven"


def test_a_plain_rejection_of_it_is_a_lost_race_and_a_confirmation_its_intent_met(
    client: TestClient, rig: Rig
) -> None:
    rejected = client.post(REJECT, json={"read_id": str(rig.read.id)})
    confirmed = client.post(
        "/api/offers/1/posting-match/confirm", json={"read_id": str(rig.read.id)}
    )

    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "posting_match_changed"
    assert "read the Offer again" in rejected.json()["error"]["message"]
    assert confirmed.status_code == 200
    assert confirmed.json()["data"]["offer"]["hydration"] == "driven"


def test_an_unknown_kind_is_refused(client: TestClient, rig: Rig) -> None:
    refused = client.post(REJECT, json={"read_id": str(rig.read.id), "kind": "other"})

    assert refused.status_code == 422
    assert client.get("/api/offers/1").json()["data"]["hydration"] == "driven"
