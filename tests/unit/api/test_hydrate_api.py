"""``POST /api/offers/{ref}/hydrate`` (story 3.2), the add over a digest Offer, and the client."""

from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.offer_client import OfferApiError, OfferClient
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.manual_offer import HYDRATED_EVENT, MAX_TEXT_LENGTH, ManualOfferService
from scripts.export_openapi import build_schema
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
TEXT = "PROPULSE-HYDRATE-API-8d11: the full posting of a Solution Architect role."
APPLY_URL = "https://jobs.example.com/apply/42?utm_source=x"


class Rig:
    """An app over an in-memory store holding one digest Offer, #1."""

    def __init__(self) -> None:
        self.offers = MemoryOffers()
        self.queued: list[Offer] = []
        self.digest = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id="4012345678",
                title="Solution Architect",
                company="Example Corp",
                location="Paris",
                listing_url="https://www.linkedin.com/jobs/view/4012345678",
                snippet="We are hiring.",
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        service = ManualOfferService(self.offers, on_hydrated=self.queued.append)
        self.app = create_app(lambda: GREEN, offers=service, ttl=0)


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
    with TestClient(rig.app, headers=CLI) as test_client:
        yield test_client


def test_hydrating_a_digest_offer_answers_it_hydrated(client: TestClient, rig: Rig) -> None:
    response = client.post("/api/offers/1/hydrate", json={"text": TEXT, "apply_url": APPLY_URL})

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert data["previous_hydration"] == "snippet_only"
    assert data["application_created"] is True
    offer = data["offer"]
    assert (offer["hydration"], offer["description"]) == ("pasted", TEXT)
    assert offer["apply_url"] == APPLY_URL
    assert [queued.id for queued in rig.queued] == [rig.digest.id]


def test_the_frontend_may_hydrate_from_its_own_page(rig: Rig) -> None:
    with TestClient(rig.app, headers=APP) as app_client:
        response = app_client.post("/api/offers/1/hydrate", json={"text": TEXT})

    assert response.status_code == 200
    assert "apply_url" not in response.json()["data"]["offer"]  # unset: omitted, not null


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-ProPulse-Client": "page"},
        {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"},
    ],
)
def test_another_client_or_site_is_refused_and_nothing_written(
    rig: Rig, headers: dict[str, str]
) -> None:
    with TestClient(rig.app, headers=headers) as bare:
        response = bare.post("/api/offers/1/hydrate", json={"text": TEXT})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    assert rig.offers.get(rig.digest.id) == rig.digest


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"text": ""}, "text"),
        ({"text": "  \n "}, "text"),
        ({"text": "x" * (MAX_TEXT_LENGTH + 1)}, "text"),
        ({"text": TEXT, "apply_url": "javascript:alert(1)"}, "apply_url"),
        ({"text": TEXT, "apply_url": "https://u:p@example.com/"}, "apply_url"),
        ({"text": TEXT, "apply_url": 7}, "apply_url"),
        ({"apply_url": APPLY_URL}, "text"),
        ({"text": 42}, "text"),
        ({"text": TEXT, "status": "submitted_manually"}, "status"),
    ],
    ids=[
        "empty",
        "blank",
        "too-long",
        "scheme",
        "credentials",
        "url-not-string",
        "missing",
        "text-not-string",
        "no-status-field",
    ],
)
def test_bad_input_is_422_naming_the_field_and_writes_nothing(
    client: TestClient, rig: Rig, sink: RecordingSink, body: dict[str, object], field: str
) -> None:
    response = client.post("/api/offers/1/hydrate", json=body)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert error["message"].startswith(f"{field}: ")
    assert rig.offers.get(rig.digest.id) == rig.digest
    assert rig.offers.applications == {}
    assert rig.queued == []
    assert sink.by_event(HYDRATED_EVENT) == []
    assert "PROPULSE-HYDRATE-API" not in response.text


@pytest.mark.parametrize("raw", [b"[1]", b"not json", b'"text"'])
def test_a_body_that_is_not_an_object_is_invalid_input(client: TestClient, raw: bytes) -> None:
    response = client.post("/api/offers/1/hydrate", content=raw)

    assert response.status_code == 422
    assert response.json()["error"]["message"].startswith("body: ")


def test_an_oversized_body_is_refused_before_parsing(client: TestClient) -> None:
    response = client.post("/api/offers/1/hydrate", content=b"x" * 1_000_001)

    assert response.status_code == 422
    assert response.json()["error"]["message"] == "body: is too large"


def test_an_unknown_offer_is_404(client: TestClient) -> None:
    response = client.post("/api/offers/999/hydrate", json={"text": TEXT})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "offer_not_found"


def test_a_malformed_ref_is_422(client: TestClient) -> None:
    response = client.post("/api/offers/abc/hydrate", json={"text": TEXT})

    assert response.status_code == 422
    assert response.json()["error"]["message"].startswith("ref: ")


def test_the_detail_carries_the_apply_url_and_the_list_leaves_it_out(client: TestClient) -> None:
    client.post("/api/offers/1/hydrate", json={"text": TEXT, "apply_url": APPLY_URL})

    assert client.get("/api/offers/1").json()["data"]["apply_url"] == APPLY_URL
    [listed] = client.get("/api/offers").json()["data"]
    assert "apply_url" not in listed
    assert "description" not in listed


def test_an_add_over_the_digest_offer_answers_it_hydrated(client: TestClient, rig: Rig) -> None:
    body = {
        "url": APPLY_URL,
        "title": "SOLUTION architect",
        "company": "Example Corp",
        "location": "Paris",
        "text": TEXT,
    }

    response = client.post("/api/offers", json=body)

    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["created"], data["hydrated"]) == (False, True)
    assert data["offer"]["display_no"] == 1
    assert data["offer"]["description"] == TEXT
    again = client.post("/api/offers", json={**body, "text": "Another text."}).json()["data"]
    assert (again["created"], again["hydrated"]) == (False, False)
    assert again["offer"]["description"] == TEXT


def test_the_schema_types_the_hydrate_route() -> None:
    operation = build_schema()["paths"]["/api/offers/{ref}/hydrate"]["post"]

    body = operation["requestBody"]["content"]["application/json"]["schema"]
    assert set(body["properties"]) == {"text", "apply_url"}
    assert "required" not in body  # a URL alone may stand for the text (story 8.4c)
    ok = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ok.endswith("/HydratedEnvelope")
    assert {"403", "404", "422", "500"} <= set(operation["responses"])


# --------------------------------------------------------------------------- the client


def test_the_client_hydrates_through_the_app(client: TestClient) -> None:
    offer_client = OfferClient(client)

    hydrated = offer_client.hydrate(1, text=TEXT, apply_url=None)

    assert hydrated.previous_hydration == "snippet_only"
    assert hydrated.application_created
    assert hydrated.offer.hydration == "pasted"
    assert hydrated.offer.apply_url is None
    with pytest.raises(OfferApiError) as raised:
        offer_client.hydrate(2, text=TEXT, apply_url=None)
    assert raised.value.code == "offer_not_found"


def test_the_client_rejects_a_bad_answer() -> None:
    answer = httpx.Response(200, json={"ok": True, "data": {"offer": {}}})
    transport = httpx.MockTransport(lambda request: answer)
    offer_client = OfferClient(httpx.Client(base_url="http://127.0.0.1:8000", transport=transport))

    with pytest.raises(OfferApiError) as raised:
        offer_client.hydrate(1, text=TEXT, apply_url=None)

    assert raised.value.code == "bad_response"
