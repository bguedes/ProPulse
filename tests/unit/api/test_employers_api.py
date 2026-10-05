"""Story 8.6a: the registry proposals' routes: read, accept (both places), reject, reject one
offer's match, exclude a company, revoke."""

from collections.abc import Callable, Iterator
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.domain.employers import AtsKind, Employer, EmployerRegistry
from propulse.domain.offers import Offer, OfferHydration
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.domain.registry_proposals import MatchedPosting, NewProbe, ProbeOutcome, StoredProbe
from propulse.pipeline.registry import LiveRegistry
from propulse.pipeline.registry_proposals import RegistryProposals
from propulse.ports.errors import OfferNotFound, StoreUnavailable
from scripts.export_openapi import build_schema
from tests.fixtures.registry import MemoryEmployerRegistry, digest_offer
from tests.fixtures.resolution import MemoryPostingMatches

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
SECRET = b"\x03" * 32
URL = "https://jobs.lever.co/adventureworks/c94ba45c-ea6f-cfae-d4c0-769f8a002651"
URL_2 = "https://jobs.lever.co/adventureworks/2"
OFFER = digest_offer("Adventure Works", "Delivery Lead", location="Brussels", number=7)
OTHER = digest_offer("Adventure Works", "Backend Engineer", number=8)
UNMATCHED = digest_offer("Adventure Works", "Chef", number=9)
MATCH = MatchedPosting(OFFER.id, "Delivery Lead", "Brussels", URL, 1000)
MATCH_2 = MatchedPosting(OTHER.id, "Backend Engineer", "Paris", URL_2, 900)


class Rig:
    """The routes over an in-memory store holding one proposal for Adventure Works."""

    def __init__(self, file: EmployerRegistry | None = None) -> None:
        self.store = MemoryEmployerRegistry()
        self.live = LiveRegistry(file or EmployerRegistry(), self.store, lambda: SECRET)
        self.offers = [OFFER, OTHER, UNMATCHED]
        self.confirmed: list[str] = []
        self.decisions = MemoryPostingMatches()
        self.proposal: StoredProbe = self.store.add_probe(
            NewProbe(
                "Adventure Works",
                "adventure works",
                AtsKind.LEVER,
                "adventureworks",
                ProbeOutcome.PROPOSED,
                None,
                (MATCH, MATCH_2),
                "0" * 16,
            )
        )
        self.service = RegistryProposals(
            self.store,
            self.live.merged,
            self.live.strict,
            lambda: list(self.offers),
            self.get,
            decisions=self.decisions,
            secret=lambda: SECRET,
            invalidate=self.live.invalidate,
            requeue=self.requeue,
            confirm=self.confirm,
        )
        self.app = create_app(lambda: GREEN, registry_proposals=self.service, ttl=0)

    def get(self, ref: UUID | int) -> Offer:
        found = next((o for o in self.offers if ref in {o.id, o.display_no}), None)
        if found is None:
            raise OfferNotFound("no Offer has this id or number")
        return found

    def requeue(self, only: Callable[[str], bool]) -> int:
        return sum(1 for offer in self.offers if only(offer.company))

    def confirm(self, offer_id: UUID, entry: Employer, url: str) -> OfferHydration:
        self.confirmed.append(url)
        offer = self.get(offer_id).model_copy(update={"hydration": "driven"})
        return OfferHydration(offer=offer, previous="snippet_only", application_created=True)


@pytest.fixture
def rig() -> Rig:
    return Rig()


@pytest.fixture
def client(rig: Rig) -> Iterator[TestClient]:
    with TestClient(rig.app, headers=APP) as test_client:
        yield test_client


def _path(rig: Rig, action: str) -> str:
    return f"/api/employers/proposals/{rig.proposal.id}/{action}"


def test_the_proposals_are_read_without_any_fetch(client: TestClient, rig: Rig) -> None:
    answer = client.get("/api/employers/proposals")

    assert answer.status_code == 200
    data = answer.json()["data"]
    (proposal,) = data["proposals"]
    assert proposal["id"] == str(rig.proposal.id)
    assert proposal["kind"] == "lever"
    assert proposal["board"] == "jobs.lever.co/adventureworks"
    assert proposal["board_url"] == "https://jobs.lever.co/adventureworks"
    assert proposal["match"] == {
        "offer_id": str(OFFER.id),
        "title": "Delivery Lead",
        "location": "Brussels",
        "url": URL,
        "similarity": 1000,
    }
    assert data["accepted"] == []
    assert answer.headers["Cache-Control"] == "no-store"


def test_accepting_from_the_morning_list_declares_without_confirming(
    client: TestClient, rig: Rig
) -> None:
    answer = client.post(_path(rig, "accept"), json={})

    assert answer.status_code == 200
    data = answer.json()["data"]
    assert data["queued"] == 3  # that employer's offers
    assert data["confirmed"] is False
    assert data["state"]["proposals"] == []
    (entry,) = data["state"]["accepted"]
    assert entry["id"] == data["entry_id"]
    assert rig.confirmed == []


def test_an_empty_body_is_the_morning_lists_acceptance(client: TestClient, rig: Rig) -> None:
    assert client.post(_path(rig, "accept")).json()["data"]["confirmed"] is False


def test_accepting_from_the_brief_confirms_that_offers_match(client: TestClient, rig: Rig) -> None:
    answer = client.post(_path(rig, "accept"), json={"offer": OFFER.display_no})

    assert answer.json()["data"]["confirmed"] is True
    assert rig.confirmed == [URL]


def test_an_offer_outside_the_evidence_is_invalid_input(client: TestClient, rig: Rig) -> None:
    for action in ("accept", "reject-match"):
        answer = client.post(_path(rig, action), json={"offer": UNMATCHED.display_no})
        assert answer.status_code == 422
        assert answer.json()["error"]["code"] == "invalid_input"
    assert rig.store.stored_declarations == []


def test_one_offers_match_is_set_aside_and_the_board_stays(client: TestClient, rig: Rig) -> None:
    answer = client.post(_path(rig, "reject-match"), json={"offer": OFFER.display_no})

    assert answer.status_code == 200
    (proposal,) = answer.json()["data"]["state"]["proposals"]
    assert [m["offer_id"] for m in proposal["matches"]] == [str(OTHER.id)]
    assert rig.store.stored_declarations == []
    assert client.post(_path(rig, "reject-match"), json={}).status_code == 422


def test_excluding_a_company_answers_the_proposals_as_now_shown(
    client: TestClient, rig: Rig
) -> None:
    answer = client.post(_path(rig, "exclude"))

    assert answer.status_code == 200
    assert answer.json()["data"]["state"]["proposals"] == []


@pytest.mark.parametrize(
    "headers",
    [{"X-ProPulse-Client": "app", "Sec-Fetch-Site": "cross-site"}, {"X-ProPulse-Client": "other"}],
)
@pytest.mark.parametrize(
    "path",
    [
        "proposals/{p}/accept",
        "proposals/{p}/reject",
        "proposals/{p}/reject-match",
        "proposals/{p}/exclude",
        "entries/{p}/revoke",
    ],
)
def test_every_decision_route_is_guarded(rig: Rig, headers: dict[str, str], path: str) -> None:
    with TestClient(rig.app) as bare:
        answer = bare.post(f"/api/employers/{path.format(p=rig.proposal.id)}", headers=headers)

    assert answer.status_code == 403
    assert rig.store.stored_declarations == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("proposals/not-a-uuid/accept", {}),
        ("proposals/not-a-uuid/reject", None),
        ("proposals/not-a-uuid/exclude", None),
        ("entries/not-a-uuid/revoke", None),
        ("proposals/{p}/accept", {"offer": "7"}),
        ("proposals/{p}/accept", {"offer": 0}),
        ("proposals/{p}/accept", {"offer": 7, "extra": True}),
    ],
)
def test_a_malformed_request_is_invalid_input(
    client: TestClient, rig: Rig, path: str, body: object
) -> None:
    answer = client.post(f"/api/employers/{path.format(p=rig.proposal.id)}", json=body)

    assert answer.status_code == 422
    assert answer.json()["error"]["code"] == "invalid_input"
    assert rig.store.stored_declarations == []


def test_a_decided_proposal_is_409_and_an_unknown_offer_404(client: TestClient, rig: Rig) -> None:
    unknown = client.post(_path(rig, "accept"), json={"offer": 99})
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "offer_not_found")

    assert client.post(_path(rig, "reject")).status_code == 200
    again = client.post(_path(rig, "accept"), json={})
    assert (again.status_code, again.json()["error"]["code"]) == (409, "proposal_not_pending")


def test_revoking_answers_the_proposals_as_now_shown(client: TestClient, rig: Rig) -> None:
    entry_id = client.post(_path(rig, "accept"), json={}).json()["data"]["entry_id"]

    revoked = client.post(f"/api/employers/entries/{entry_id}/revoke")

    assert revoked.status_code == 200
    assert revoked.json()["data"]["state"] == {"proposals": [], "accepted": [], "shadowed": []}
    again = client.post(f"/api/employers/entries/{entry_id}/revoke")
    assert (again.status_code, again.json()["error"]["code"]) == (409, "entry_not_active")


def test_a_decision_stands_when_the_state_after_it_cannot_be_read(rig: Rig) -> None:
    real = rig.service.state

    def failing() -> object:
        raise StoreUnavailable("down")

    rig.service.state = failing  # type: ignore[method-assign]
    with TestClient(rig.app, headers=APP) as client:
        answer = client.post(_path(rig, "accept"), json={})
        rejected = client.post(f"/api/employers/entries/{answer.json()['data']['entry_id']}/revoke")

    assert answer.status_code == 200
    assert answer.json()["data"]["state"] is None
    assert len(rig.store.stored_declarations) == 2  # committed first
    assert rejected.json()["data"] == {"state": None}
    rig.service.state = real  # type: ignore[method-assign]


def test_an_entry_already_declared_is_409() -> None:
    file = EmployerRegistry(
        (Employer(name="AW", aliases=("Adventure Works",), kind=AtsKind.LEVER, board="aw"),)
    )
    rig = Rig(file)
    with TestClient(rig.app, headers=APP) as client:
        answer = client.post(_path(rig, "accept"), json={})

    assert (answer.status_code, answer.json()["error"]["code"]) == (
        409,
        "employer_already_declared",
    )


def test_a_store_failure_is_500_without_its_message(rig: Rig) -> None:
    rig.store.fail = StoreUnavailable("secret path /data/propulse.db")
    with TestClient(rig.app, headers=APP) as client:
        answer = client.get("/api/employers/proposals")

    assert (answer.status_code, answer.json()["error"]["code"]) == (500, "store_unavailable")
    assert "secret" not in answer.text


def test_the_schema_names_the_six_routes() -> None:
    paths = build_schema()["paths"]

    assert "get" in paths["/api/employers/proposals"]
    for action in ("accept", "reject", "reject-match", "exclude"):
        assert "post" in paths[f"/api/employers/proposals/{{proposal_id}}/{action}"]
    assert "post" in paths["/api/employers/entries/{entry_id}/revoke"]
