"""The detail's generation readiness (story 9.1): one closed value, derived on the server."""

from collections.abc import Iterator, Mapping
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.offer_readiness import ReadinessSources
from propulse.domain.offers import (
    GenerationReadiness,
    Offer,
    OfferSummary,
    Paused,
    RawOffer,
    ReadinessFacts,
    generation_readiness,
)
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.scoring import NOW, MemoryCriteria, MemoryScores, criteria_version, new_score

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
LONG_SNIPPET = (
    "Lead architect for a data platform, retrieval-augmented generation and cloud, hybrid in "
    "Paris, English spoken. You design the target architecture, lead the pre-sales workshops "
    "and coach two engineers on evaluation, observability and cost control."
)
THIN_SNIPPET = "Architect, Paris."
TEXT = "PROPULSE-OFFER-TEXT: the full posting, with its missions and its requirements."
PARKED = Paused.of("cost_cap", "2026-10")


class Rig:
    def __init__(self, *, scoring: bool = True) -> None:
        self.offers = MemoryOffers()
        self.scores = MemoryScores()
        self.has_cv: bool | Exception = True
        self.parked: dict[UUID, Paused] = {}
        self.failed: set[UUID] = set()
        service = OfferScoring(
            self.offers,
            self.scores,
            MemoryCriteria(criteria_version().criteria),
            lambda offer, force=False: pytest.fail("nothing is scored on read"),
            threshold=50,
            clock=lambda: NOW,
            parked=lambda: self.parked,
        )
        app = create_app(
            lambda: GREEN,
            offers=ManualOfferService(self.offers),
            scoring=service if scoring else None,
            readiness=ReadinessSources(
                cv_present=self.cv_present, score_failed=lambda offer_id: offer_id in self.failed
            ),
            ttl=0,
        )
        self.client = TestClient(app, headers=CLI)

    def cv_present(self) -> bool:
        if isinstance(self.has_cv, Exception):
            raise self.has_cv
        return self.has_cv

    def snippet_offer(self, snippet: str = LONG_SNIPPET) -> Offer:
        raw = RawOffer(
            source="linkedin",
            native_id=f"li-{len(self.offers.offers) + 1}",
            title="Solution Architect",
            company="Corp",
            location="Paris",
            snippet=snippet,
            listing_url="https://www.linkedin.com/jobs/view/1",
        )
        return self.offers.add(raw, hydration="snippet_only", description=None).offer

    def hydrate(self, offer: Offer) -> Offer:
        done = self.offers.hydrate(offer.id, description=TEXT, apply_url=None, hydration="pasted")
        assert done is not None
        return done.offer

    def detail(self, offer: Offer) -> Mapping[str, Any]:
        response = self.client.get(f"/api/offers/{offer.display_no}")
        assert response.status_code == 200
        data: Mapping[str, Any] = response.json()["data"]
        return data

    def readiness(self, offer: Offer) -> Mapping[str, Any]:
        found: Mapping[str, Any] = self.detail(offer)["generation_readiness"]
        return found


def _state(state: str) -> dict[str, Any]:
    return {"state": state, "reason": None, "retry_on": None}


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


@pytest.fixture
def rig() -> Iterator[Rig]:
    built = Rig()
    with built.client:
        yield built


def test_a_snippet_only_offer_is_not_hydrated(rig: Rig) -> None:
    assert rig.readiness(rig.snippet_offer()) == _state("not_hydrated")


def test_a_thin_offer_needs_its_posting_never_scoring(rig: Rig) -> None:
    assert rig.readiness(rig.snippet_offer(THIN_SNIPPET)) == _state("needs_posting")


def test_a_hidden_offer_says_so(rig: Rig) -> None:
    offer = rig.hydrate(rig.snippet_offer())
    rig.offers._replace(offer.model_copy(update={"is_hidden": True}))

    assert rig.readiness(offer) == _state("hidden")


def test_a_hydrated_offer_whose_score_judged_its_snippet_is_scoring(rig: Rig) -> None:
    offer = rig.snippet_offer()
    rig.scores.add(new_score(offer.id, text=offer))  # the guess on the snippet
    hydrated = rig.hydrate(offer)

    detail = rig.detail(hydrated)

    assert detail["generation_readiness"] == _state("scoring")
    assert "score" not in detail


def test_the_score_landing_makes_it_ready(rig: Rig) -> None:
    hydrated = rig.hydrate(rig.snippet_offer())
    assert rig.readiness(hydrated)["state"] == "scoring"

    rig.scores.add(new_score(hydrated.id, text=hydrated))

    assert rig.readiness(hydrated) == _state("ready")


def test_a_failed_scoring_says_so_rather_than_scoring(rig: Rig) -> None:
    hydrated = rig.hydrate(rig.snippet_offer())
    rig.failed.add(hydrated.id)

    assert rig.readiness(hydrated) == _state("scoring_failed")


def test_a_parked_score_names_its_reason_and_its_retry_day(rig: Rig) -> None:
    hydrated = rig.hydrate(rig.snippet_offer())
    rig.parked[hydrated.id] = PARKED

    assert rig.readiness(hydrated) == {
        "state": "score_parked",
        "reason": "cost_cap",
        "retry_on": "2026-11-01",
    }


def test_without_a_cv_it_says_so(rig: Rig) -> None:
    hydrated = rig.hydrate(rig.snippet_offer())
    rig.scores.add(new_score(hydrated.id, text=hydrated))
    rig.has_cv = False

    assert rig.readiness(hydrated)["state"] == "no_cv"


def test_an_unreadable_cv_store_leaves_the_readiness_unknown(rig: Rig, sink: RecordingSink) -> None:
    hydrated = rig.hydrate(rig.snippet_offer())
    rig.has_cv = StoreUnavailable("down")

    detail = rig.detail(hydrated)

    assert detail.get("generation_readiness") is None
    [failed] = sink.by_event("api.request_failed")
    assert failed.status == "generation_readiness_failed"


def test_without_scoring_wired_the_readiness_is_omitted_never_stuck() -> None:
    rig = Rig(scoring=False)
    with rig.client:
        hydrated = rig.hydrate(rig.snippet_offer())

        assert rig.detail(hydrated).get("generation_readiness") is None


def test_the_list_leaves_it_out(rig: Rig) -> None:
    rig.hydrate(rig.snippet_offer())

    listed = rig.client.get("/api/offers").json()["data"]

    assert all("generation_readiness" not in row for row in listed)
    assert "generation_readiness" not in OfferSummary.model_fields


def _facts(**changes: Any) -> ReadinessFacts:  # noqa: ANN401
    base: dict[str, Any] = {"hydrated": True, "has_cv": True, "scored": False}
    return ReadinessFacts(**{**base, **changes})


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (_facts(hidden=True, thin=True, hydrated=False), "hidden"),
        (_facts(thin=True, hydrated=False, has_cv=False), "needs_posting"),
        (_facts(hydrated=False, has_cv=False, paused=PARKED), "not_hydrated"),
        (_facts(has_cv=False, scored=True), "no_cv"),
        (_facts(scored=True, failed=True), "ready"),
        (_facts(paused=PARKED, failed=True), "score_parked"),
        (_facts(failed=True), "scoring_failed"),
        (_facts(), "scoring"),
    ],
)
def test_the_readiness_rule(facts: ReadinessFacts, expected: str) -> None:
    assert generation_readiness(facts).state == expected


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "score_parked"},
        {"state": "ready", "reason": "cost_cap"},
        {"state": "scoring", "retry_on": date(2026, 11, 1)},
    ],
)
def test_a_reason_and_a_retry_day_come_only_with_a_parked_score(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="reason"):
        GenerationReadiness.model_validate(fields)
