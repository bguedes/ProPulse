"""The Offer router, the ``offer`` CLI's HTTP client, and the ``offer`` projection."""

import io
import socket
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.offer_client import OfferApiError, OfferClient
from propulse.api.offers import parse_ref
from propulse.domain.ats import REGISTRY_VERSION
from propulse.domain.cv import CvDocument
from propulse.domain.inputs import InputVersion
from propulse.domain.offers import Offer, OfferAddOutcome, OfferDTO
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.field_list import FieldListValues
from propulse.pipeline.manual_offer import MAX_TEXT_LENGTH, ManualOfferService
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import cv_version

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
RED = GateReport(
    results=tuple(
        CheckResult(
            precondition=item,
            outcome=CheckOutcome.FAIL if item is Precondition.KEYCHAIN else CheckOutcome.BLOCKED,
            resolved="no",
            remedy="fix it" if item is Precondition.KEYCHAIN else None,
        )
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
TEXT = "We are hiring a Solution Architect in Paris."
BODY = {
    "url": "https://example.com/jobs/1?utm_source=x",
    "title": "Solution Architect",
    "company": "Example Corp",
    "location": "Paris",
    "text": TEXT,
}


class Failing:
    """A service whose every call raises ``error``."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def add(
        self, *, url: str, title: str, company: str, location: str | None, text: str
    ) -> OfferAddOutcome:
        raise self.error

    def get(self, ref: UUID | int) -> Offer:
        raise self.error

    def list(self) -> list[Offer]:
        raise self.error


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(lambda: GREEN, offers=ManualOfferService(MemoryOffers()), ttl=0)
    with TestClient(app, headers=CLI) as test_client:
        yield test_client


def test_a_new_offer_is_201_with_created_true(client: TestClient) -> None:
    response = client.post("/api/offers", json=BODY)

    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["ok"] is True
    assert body["data"]["created"] is True
    offer = body["data"]["offer"]
    assert offer["display_no"] == 1
    assert offer["native_id"] == "https://example.com/jobs/1"
    assert offer["source"] == "manual"
    assert offer["hydration"] == "pasted"
    assert offer["posted_date"] is None
    assert not {"score", "score_band", "target_language"} & offer.keys()


def test_the_same_offer_again_is_200_with_the_existing_offer(client: TestClient) -> None:
    first = client.post("/api/offers", json=BODY).json()["data"]["offer"]

    again = client.post("/api/offers", json={**BODY, "url": "https://example.com/jobs/1#x"})

    assert again.status_code == 200
    assert again.json()["data"] == {"created": False, "hydrated": False, "offer": first}


def test_post_needs_the_cli_header() -> None:
    app = create_app(lambda: GREEN, offers=ManualOfferService(MemoryOffers()), ttl=0)
    with TestClient(app) as bare:
        response = bare.post("/api/offers", json=BODY)

        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
        assert bare.get("/api/offers").json()["data"] == []


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({**BODY, "text": ""}, "text"),
        ({**BODY, "text": "x" * (MAX_TEXT_LENGTH + 1)}, "text"),
        ({**BODY, "url": "file:///etc/passwd"}, "url"),
        ({**BODY, "title": "t" * 301}, "title"),
        ({key: value for key, value in BODY.items() if key != "company"}, "company"),
        ({**BODY, "title": 42}, "title"),
        ({**BODY, "extra": "x"}, "extra"),
    ],
)
def test_bad_input_is_422_naming_the_field(
    client: TestClient, body: dict[str, object], field: str
) -> None:
    response = client.post("/api/offers", json=body)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert error["message"].startswith(f"{field}: ")
    assert client.get("/api/offers").json()["data"] == []


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]", b"null"])
def test_a_body_that_is_not_an_object_is_invalid_input(client: TestClient, raw: bytes) -> None:
    response = client.post("/api/offers", content=raw)

    assert response.status_code == 422
    assert response.json()["error"]["message"].startswith("body: ")


def test_an_oversized_body_is_refused_before_parsing(client: TestClient) -> None:
    response = client.post("/api/offers", content=b"x" * 1_000_001)

    assert response.status_code == 422
    assert response.json()["error"]["message"].startswith("body: ")


def test_invalid_input_never_echoes_the_text(client: TestClient) -> None:
    secret = "SECRET-OFFER-TEXT"
    response = client.post("/api/offers", json={**BODY, "text": 7, "title": secret, "x": secret})

    assert secret not in response.text


def test_show_by_number_or_uuid_and_list_newest_first(client: TestClient) -> None:
    first = client.post("/api/offers", json=BODY).json()["data"]["offer"]
    second_body = {**BODY, "url": "https://example.com/2", "title": "Data Architect"}
    second = client.post("/api/offers", json=second_body).json()["data"]["offer"]

    assert client.get("/api/offers/1").json()["data"] == first
    assert client.get(f"/api/offers/{second['id']}").json()["data"] == second
    listed = client.get("/api/offers").json()
    assert listed["ok"] is True
    assert [offer["display_no"] for offer in listed["data"]] == [2, 1]


@pytest.mark.parametrize("ref", ["999", str(2**63 - 1), str(UUID(int=0))])
def test_an_unknown_offer_is_404(client: TestClient, ref: str) -> None:
    response = client.get(f"/api/offers/{ref}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "offer_not_found"


@pytest.mark.parametrize("ref", ["not-an-id", "１", str(2**63), "9" * 40, "9" * 4301])
def test_a_malformed_ref_is_422_naming_the_ref(client: TestClient, ref: str) -> None:
    response = client.get(f"/api/offers/{ref}")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert error["message"].startswith("ref: ")


def test_parse_ref() -> None:
    assert parse_ref("12") == 12
    assert parse_ref(str(UUID(int=5))) == UUID(int=5)
    assert parse_ref("-1") is None
    assert parse_ref("") is None
    assert parse_ref(str(2**63 - 1)) == 2**63 - 1
    assert parse_ref(str(2**63)) is None
    assert parse_ref("0" * 5000 + "7") == 7
    assert parse_ref("9" * 100_000) is None  # past Python's int() digit limit, no ValueError


def test_the_offer_routes_sit_behind_the_gate() -> None:
    app = create_app(lambda: RED, offers=ManualOfferService(MemoryOffers()), ttl=0)
    with TestClient(app, headers=CLI) as blocked:
        assert blocked.post("/api/offers", json=BODY).status_code == 503
        assert blocked.get("/api/offers").status_code == 503
        assert blocked.get("/api/offers/1").status_code == 503
        assert blocked.get(f"/api/offers/{UUID(int=1)}").status_code == 503


@pytest.mark.parametrize(
    ("error", "code", "status"),
    [
        (StoreUnavailable("SELECT secret FROM offers"), "store_unavailable", 500),
        (RuntimeError("boom secret"), "offer_failed", 500),
    ],
)
def test_failures_are_envelopes_without_their_message(
    error: Exception, code: str, status: int
) -> None:
    app = create_app(lambda: GREEN, offers=Failing(error), ttl=0)
    with TestClient(app, headers=CLI, raise_server_exceptions=False) as failing:
        for response in (
            failing.post("/api/offers", json=BODY),
            failing.get("/api/offers"),
            failing.get("/api/offers/1"),
        ):
            assert response.status_code == status
            assert response.json()["error"]["code"] == code
            assert "secret" not in response.text


# --------------------------------------------------------------------------- the client


def test_the_client_round_trips_through_the_app(client: TestClient) -> None:
    offer_client = OfferClient(client)

    added = offer_client.add(
        url=BODY["url"],
        title="Solution Architect",
        company="Example Corp",
        location=None,
        text=TEXT,
    )
    offer = added.offer

    assert added.created
    assert not added.hydrated
    assert offer_client.get(1) == offer
    assert offer_client.get(offer.id) == offer
    # The list leaves the text out (story 2.6); the detail carries it.
    assert offer_client.list() == [offer.model_copy(update={"description": None})]
    assert offer.description == TEXT
    with pytest.raises(OfferApiError) as raised:
        offer_client.get(2)
    assert raised.value.code == "offer_not_found"


def _mock(handler: httpx.MockTransport) -> OfferClient:
    return OfferClient(httpx.Client(base_url="http://127.0.0.1:8000", transport=handler))


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(200, text="<html>"), "bad_response"),
        (httpx.Response(200, json=[1]), "bad_response"),
        (httpx.Response(200, json={"ok": True, "data": {"created": "yes"}}), "bad_response"),
        (
            httpx.Response(200, json={"ok": True, "data": {"created": True, "offer": {}}}),
            "bad_response",
        ),
        (httpx.Response(500, json={"ok": False, "error": "x"}), "bad_response"),
        (
            httpx.Response(422, json={"ok": False, "error": {"code": "invalid_input"}}),
            "invalid_input",
        ),
    ],
)
def test_the_client_rejects_bad_envelopes(response: httpx.Response, code: str) -> None:
    offer_client = _mock(httpx.MockTransport(lambda request: response))

    with pytest.raises(OfferApiError) as raised:
        offer_client.add(url="u", title="t", company="c", location=None, text="x")

    assert raised.value.code == code


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError("refused"), "app_unreachable"),
        (httpx.ReadTimeout("slow"), "app_timeout"),
    ],
)
def test_the_client_names_transport_failures(error: Exception, code: str) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(OfferApiError) as raised:
        _mock(httpx.MockTransport(fail)).list()

    assert raised.value.code == code


# --------------------------------------------------------------------------- the projection


def _dto(**changes: object) -> OfferDTO:
    service = ManualOfferService(MemoryOffers())
    observability.configure(None)
    offer = service.add(
        url="https://example.com/1", title="Architect", company="Corp", location=None, text=TEXT
    ).offer
    computed = {"is_aging": False, "age_label": "1d"}
    return OfferDTO.model_validate({**offer.model_dump(), **computed, **changes})


def test_show_gives_the_text_as_a_length_and_hash_only() -> None:
    lines = observability.render_offer(_dto())

    assert lines[0].startswith("Offer #1 ")
    assert "location: -" in lines
    assert f"text: {len(TEXT)} characters, hash " in lines[-1]
    assert all(TEXT not in line for line in lines)


def test_show_adds_the_score_once_scored_and_names_a_missing_text() -> None:
    lines = observability.render_offer(_dto(score=91, score_band="high", description=None))

    assert "text: none" in lines
    assert lines[-1] == "score: 91 (high)"


def test_a_scored_aging_offer_names_its_language_and_its_age() -> None:
    dto = _dto(score=91, score_band="high", target_language="fr", is_aging=True)

    assert observability.render_offers([dto])[0] == (
        "#1 Architect | Corp | - | 91 high | target language: fr | aging"
    )
    assert observability.render_scored(dto, cache_hit=False) == (
        "Offer #1 scored 91 (high), target language: fr, aging: yes"
    )
    assert observability.render_scored(dto, cache_hit=True).endswith("aging: yes (stored result)")


def test_a_thin_offer_reads_texte_insuffisant_in_the_listing_and_the_score_line() -> None:
    dto = _dto(description=None, snippet="Architect · Corp", is_aging=True)

    assert dto.insufficient_text is True
    assert observability.render_offers([dto])[0] == (
        "#1 Architect | Corp | - | texte insuffisant | aging"
    )
    assert observability.render_scored(dto, cache_hit=False) == (
        "Offer #1 not scored: texte insuffisant, aging: yes"
    )


def test_the_listing_and_the_add_lines() -> None:
    dto = _dto(title="Arch\nitect")

    assert observability.render_offers([dto]) == ["#1 Arch\\nitect | Corp | -", "1 offer"]
    assert observability.render_offers([]) == ["0 offers"]
    assert observability.render_offers([dto, dto])[-1] == "2 offers"
    assert observability.render_offer_added(dto, created=True) == "Offer #1 created"
    assert observability.render_offer_added(dto, created=False) == "already Offer #1"
    assert observability.render_offer_added(dto, created=False, hydrated=True) == (
        "Offer #1 hydrated (was snippet_only), queued for scoring"
    )


def test_show_names_the_apply_url_only_when_set() -> None:
    assert not any(line.startswith("apply url:") for line in observability.render_offer(_dto()))

    lines = observability.render_offer(_dto(apply_url="https://e.com/apply\n1"))

    assert "apply url: https://e.com/apply\\n1" in lines


def test_a_failing_stdout_is_reported() -> None:
    class Broken(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError("closed")

    assert observability.write_offer_lines(["x"], stream=io.StringIO())
    assert not observability.write_offer_lines(["x"], stream=Broken())


# --------------------------------------------------------------------------- the field list


GREENHOUSE_URL = "https://boards.greenhouse.io/acme/jobs/1"
FIELD_PATH = "C:\\Users\\alex\\ProPulse\\offers\\{offer_id}\\Alex Example - CV.docx"


def _fields_app(version: InputVersion | None) -> TestClient:
    def host_path(offer_id: UUID, document: CvDocument) -> str | None:
        return FIELD_PATH.format(offer_id=offer_id)

    values = FieldListValues(lambda: version, host_path)
    app = create_app(
        lambda: GREEN, offers=ManualOfferService(MemoryOffers()), field_values=values, ttl=0
    )
    return TestClient(app, headers=CLI)


def _labelled(detail: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {field["label"]: field for field in detail["field_list"]["fields"]}


def test_the_detail_carries_the_field_list_and_the_list_does_not(client: TestClient) -> None:
    client.post("/api/offers", json={**BODY, "url": GREENHOUSE_URL})

    detail = client.get("/api/offers/1").json()["data"]
    listed = client.get("/api/offers").json()["data"][0]

    target = detail["field_list"]
    assert (target["ats"], target["recognised"], target["source"]) == (
        "greenhouse",
        True,
        "anticipated",
    )
    assert target["registry_version"] == REGISTRY_VERSION
    assert [field["label"] for field in target["fields"]][:3] == [
        "First name",
        "Last name",
        "Email",
    ]
    assert all(field["value"] == "" for field in target["fields"])
    assert "field_list" not in listed


def test_the_detail_fills_the_values_from_the_confirmed_cv() -> None:
    with _fields_app(cv_version()) as fields_client:
        added = fields_client.post("/api/offers", json={**BODY, "url": GREENHOUSE_URL})
        offer_id = added.json()["data"]["offer"]["id"]

        detail = fields_client.get("/api/offers/1").json()["data"]
        stored = fields_client.post("/api/offers", json={**BODY, "url": GREENHOUSE_URL})

    fields = _labelled(detail)
    assert (fields["First name"]["value"], fields["Last name"]["value"]) == ("Alex", "Example")
    assert fields["Email"]["value"] == "alex@example.com"
    assert fields["Phone"]["value"] == "+49 30 0000000"
    assert fields["Resume/CV"]["value"] == FIELD_PATH.format(offer_id=offer_id)
    assert fields["Cover letter"]["value"] == ""
    # Only the detail read fills the values; nothing else reads the CV.
    offer = stored.json()["data"]["offer"]
    assert all(field["value"] == "" for field in offer["field_list"]["fields"])


def test_without_a_confirmed_cv_every_value_is_empty() -> None:
    with _fields_app(None) as fields_client:
        fields_client.post("/api/offers", json=BODY)

        detail = fields_client.get("/api/offers/1").json()["data"]

    target = detail["field_list"]
    assert (target["ats"], target["recognised"]) == ("unknown", False)
    assert all(field["uncertain"] and field["value"] == "" for field in target["fields"])


def test_the_field_list_makes_no_outbound_call(
    monkeypatch: pytest.MonkeyPatch, sink: RecordingSink
) -> None:
    calls: list[object] = []

    def refuse(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise OSError("no network in tests")

    with _fields_app(cv_version()) as fields_client:
        fields_client.post("/api/offers", json={**BODY, "url": GREENHOUSE_URL})
        # Refused once the client runs: its event loop opens a local socket pair to start.
        monkeypatch.setattr(socket, "create_connection", refuse)
        monkeypatch.setattr(socket.socket, "connect", refuse)
        response = fields_client.get("/api/offers/1")
        monkeypatch.undo()

    assert response.status_code == 200
    assert calls == []
    assert "alex@example.com" not in str(sink.dumps())


def test_a_store_failure_reading_the_cv_leaves_the_list_unfilled(sink: RecordingSink) -> None:
    def broken() -> InputVersion | None:
        raise StoreUnavailable("down")

    values = FieldListValues(broken, lambda offer_id, document: "")
    app = create_app(
        lambda: GREEN, offers=ManualOfferService(MemoryOffers()), field_values=values, ttl=0
    )
    with TestClient(app, headers=CLI) as broken_client:
        broken_client.post("/api/offers", json=BODY)
        response = broken_client.get("/api/offers/1")

    assert response.status_code == 200
    fields = response.json()["data"]["field_list"]["fields"]
    assert all(field["value"] == "" for field in fields)
    (entry,) = sink.by_event("offer.field_values_failed")
    assert entry.status == "failed"
    assert entry.payload == {"error_type": "StoreUnavailable"}
