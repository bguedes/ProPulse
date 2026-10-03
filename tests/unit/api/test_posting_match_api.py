"""Story 8.4b: ``POST /api/offers/{ref}/posting-match/confirm`` and ``.../reject``."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.api.app import create_app
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer
from propulse.domain.postings import StoredPostingRead, read_ok
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.resolution import Candidate, NewResolutionAttempt, ResolutionStatus
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.posting_match import PostingMatches
from propulse.pipeline.resolution import ResolveStage
from scripts.export_openapi import build_schema
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import (
    REGISTRY,
    THALES_PAGE,
    FakeFetcher,
    MemoryPostingMatches,
    MemoryPostingReads,
    MemoryResolutions,
)
from tests.unit.adapters.careers.readers import FakeRun

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
BASE = "https://careers.thalesgroup.com/fr/fr/job"
URL_1, URL_2 = f"{BASE}/R1/Architecte-IA", f"{BASE}/R2/Architecte-IA"
KEY = "a" * 16
TEXT = "PROPULSE-MATCH-API-5c2e: the posting read overnight."
CONFIRM = "/api/offers/1/posting-match/confirm"
REJECT = "/api/offers/1/posting-match/reject"


class Rig:
    """An app over memory stores: digest Offer #1, resolved, its top candidate read ``ok``."""

    def __init__(self, *, matches: bool = True) -> None:
        self.offers = MemoryOffers()
        self.offer = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id="4242",
                title="Architecte IA H/F",
                company="Thales",
                location="Paris",
                listing_url="https://www.linkedin.com/jobs/view/4242",
                snippet="We are hiring.",
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        self.resolutions = MemoryResolutions()
        self.resolutions.add_attempt(
            NewResolutionAttempt(
                self.offer.id, KEY, "0" * 16, "Thales", ResolutionStatus.CANDIDATES_FOUND, None, 2
            ),
            (
                Candidate(1, "Architecte IA", None, URL_1, 900),
                Candidate(2, "Architecte IA senior", "Paris", URL_2, 700),
            ),
        )
        self.reads = MemoryPostingReads()
        self.read: StoredPostingRead = self.reads.add(
            self.offer.id, KEY, 1, read_ok(URL_1, TEXT, f"{URL_1}/apply")
        )
        self.fetcher = FakeFetcher(FakeRun(pages={URL_2: THALES_PAGE}))
        self.manual = ManualOfferService(self.offers)
        stage = ResolveStage(
            REGISTRY,
            self.fetcher,
            self.resolutions,
            index=index_employer,
            search=search_workday,
            postings=self.reads,
            read=read_posting,
        )
        service = PostingMatches(
            self.manual.get,
            self.offers,
            self.resolutions,
            self.reads,
            MemoryPostingMatches(),
            registry=REGISTRY,
            fetcher=self.fetcher,
            read_rank=stage.read_rank,
        )
        self.app = create_app(
            lambda: GREEN,
            offers=self.manual,
            posting_matches=service if matches else None,
            ttl=0,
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


def test_the_list_and_the_detail_answer_fetched_without_a_request(
    client: TestClient, rig: Rig
) -> None:
    listed = client.get("/api/offers").json()["data"]
    detail = client.get("/api/offers/1").json()["data"]

    assert listed[0]["hydration"] == "fetched"
    assert "posting_match" not in listed[0]
    assert detail["hydration"] == "fetched"
    assert detail["posting_match"] == {
        "read_id": str(rig.read.id),
        "host": "careers.thalesgroup.com",
        "title": "Architecte IA",
        "location": None,
        "rank": 1,
    }
    assert rig.fetcher.keys == []


def test_confirming_answers_the_offer_driven(client: TestClient, rig: Rig) -> None:
    response = client.post(CONFIRM, json={"read_id": str(rig.read.id)})

    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["previous_hydration"], data["application_created"]) == ("snippet_only", True)
    assert (data["offer"]["hydration"], data["offer"]["description"]) == ("driven", TEXT)
    assert data["offer"]["apply_url"] == f"{URL_1}/apply"
    assert data["offer"]["posting_match"] is None


def test_rejecting_answers_the_next_proposal(client: TestClient, rig: Rig) -> None:
    response = client.post(REJECT, json={"read_id": str(rig.read.id)})

    assert response.status_code == 200
    offer = response.json()["data"]
    assert offer["hydration"] == "fetched"
    assert (offer["posting_match"]["rank"], offer["posting_match"]["location"]) == (2, "Paris")
    assert len(rig.fetcher.keys) == 1


def test_rejecting_the_last_one_answers_the_paste_path(client: TestClient, rig: Rig) -> None:
    rig.fetcher.script.pages.clear()

    response = client.post(REJECT, json={"read_id": str(rig.read.id)})

    offer = response.json()["data"]
    assert (offer["hydration"], offer["posting_match"]) == ("snippet_only", None)


def test_a_stale_read_is_a_409(client: TestClient, rig: Rig) -> None:
    client.post(REJECT, json={"read_id": str(rig.read.id)})

    for path in (CONFIRM, REJECT):
        response = client.post(path, json={"read_id": str(rig.read.id)})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "posting_match_changed"
    assert rig.manual.get(1).hydration == "snippet_only"


def test_an_offer_pasted_meanwhile_is_a_409(client: TestClient, rig: Rig) -> None:
    rig.manual.hydrate(1, text="Pasted.", apply_url=None)

    response = client.post(CONFIRM, json={"read_id": str(rig.read.id)})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "offer_already_hydrated"
    assert rig.manual.get(1).description == "Pasted."


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-ProPulse-Client": "page"},
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_another_client_or_site_is_refused(rig: Rig, headers: dict[str, str]) -> None:
    with TestClient(rig.app, headers=headers) as bare:
        for path in (CONFIRM, REJECT):
            response = bare.post(path, json={"read_id": str(rig.read.id)})
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "forbidden"
    assert rig.manual.get(1).hydration == "snippet_only"


@pytest.mark.parametrize(
    ("path", "body", "message"),
    [
        ("/api/offers/x/posting-match/confirm", {"read_id": "x"}, "ref: "),
        (CONFIRM, {"read_id": "not-a-uuid"}, "read_id: must be a UUID"),
        (CONFIRM, {}, "read_id: is required"),
        (CONFIRM, {"read_id": "01920000-0000-7000-8000-0000000000aa", "x": 1}, "x: is not allowed"),
        (REJECT, [], "body: must be a JSON object"),
    ],
)
def test_a_malformed_request_is_a_422(
    client: TestClient, path: str, body: object, message: str
) -> None:
    response = client.post(path, json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_input"
    assert response.json()["error"]["message"].startswith(message)


def test_an_oversized_body_is_refused(client: TestClient) -> None:
    response = client.post(CONFIRM, content=b"{" + b" " * 2000 + b"}")

    assert response.status_code == 422
    assert response.json()["error"]["message"] == "body: is too large"


def test_an_unknown_offer_is_a_404(client: TestClient, rig: Rig) -> None:
    response = client.post(
        "/api/offers/9/posting-match/confirm", json={"read_id": str(rig.read.id)}
    )

    assert response.status_code == 404


def test_without_the_service_offers_keep_their_stored_hydration() -> None:
    rig = Rig(matches=False)
    with TestClient(rig.app, headers=APP) as client:
        detail = client.get("/api/offers/1").json()["data"]
        response = client.post(CONFIRM, json={"read_id": str(rig.read.id)})

    assert detail["hydration"] == "snippet_only"
    assert "posting_match" not in detail or detail["posting_match"] is None
    assert response.status_code in {404, 405}


def test_the_schema_names_the_routes_and_the_fetched_hydration() -> None:
    schema = build_schema()

    assert "/api/offers/{ref}/posting-match/confirm" in schema["paths"]
    assert "/api/offers/{ref}/posting-match/reject" in schema["paths"]
    assert "fetched" in schema["components"]["schemas"]["HydrationView"]["enum"]
    assert "fetched" not in schema["components"]["schemas"]["Hydration"]["enum"]
    assert "PostingMatch" in schema["components"]["schemas"]
