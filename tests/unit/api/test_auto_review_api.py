"""Story 9.4: the list carries each row's overnight tag and says once why the feature pauses."""

from collections.abc import Mapping, Sequence
from uuid import UUID

from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.domain.auto_generation import AutoPause, AutoReview
from propulse.domain.offers import Offer
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import NOW, MemoryCriteria, MemoryScores, criteria_version
from tests.unit.api.test_morning_list_api import CLI, GREEN, Scorer


class FakeSource:
    """Tags every Offer numbered in ``tags`` and answers ``paused``; records what it was asked."""

    def __init__(self, tags: Mapping[int, AutoReview], paused: AutoPause | None) -> None:
        self.by_no = dict(tags)
        self.paused = paused
        self.asked: list[int] = []

    def tags(self, offers: Sequence[Offer]) -> Mapping[UUID, AutoReview]:
        self.asked = [offer.display_no for offer in offers]
        return {o.id: self.by_no[o.display_no] for o in offers if o.display_no in self.by_no}

    def pause(self) -> AutoPause | None:
        return self.paused


def _client(source: FakeSource | None) -> TestClient:
    offers, scores = MemoryOffers(), MemoryScores()
    scoring = OfferScoring(
        offers,
        scores,
        MemoryCriteria(criteria_version().criteria),
        Scorer(scores),
        threshold=50,
        clock=lambda: NOW,
    )
    app = create_app(
        lambda: GREEN,
        offers=ManualOfferService(offers),
        scoring=scoring,
        criteria=scoring,
        auto_review=source,
        ttl=0,
    )
    client = TestClient(app, headers=CLI)
    for number in (1, 2):
        body = {
            "url": f"https://example.com/{number}",
            "title": f"Architect {number}",
            "company": f"Corp {number}",
            "text": "We build retrieval platforms for clients across Europe. " * 5,
        }
        assert client.post("/api/offers", json=body).status_code == 201
        assert client.post(f"/api/offers/{number}/score").status_code == 200
    return client


def test_a_tagged_row_carries_its_tag_and_the_pause_is_in_the_meta() -> None:
    source = FakeSource({1: "ready_to_review"}, AutoPause(reason="hosted_role", role="CV_ADAPTER"))

    answer = _client(source).get("/api/offers").json()

    rows = {row["display_no"]: row for row in answer["data"]}
    assert rows[1]["auto_review"] == "ready_to_review"
    assert "auto_review" not in rows[2]
    assert answer["meta"]["auto_generation"] == {"reason": "hosted_role", "role": "CV_ADAPTER"}
    assert sorted(source.asked) == [1, 2]


def test_the_cost_cap_pause_names_no_role() -> None:
    answer = _client(FakeSource({}, AutoPause(reason="cost_cap_month"))).get("/api/offers").json()

    assert answer["meta"]["auto_generation"] == {"reason": "cost_cap_month"}


def test_without_a_source_nothing_is_tagged_or_paused() -> None:
    answer = _client(None).get("/api/offers").json()

    assert all("auto_review" not in row for row in answer["data"])
    assert "auto_generation" not in answer["meta"]


def test_the_detail_carries_no_list_tag() -> None:
    client = _client(FakeSource({1: "generation_failed"}, None))

    detail = client.get("/api/offers/1").json()["data"]

    assert "auto_review" not in detail
