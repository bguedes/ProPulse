"""Quick fix QF-1 end to end on a real store: the HTTP morning list, the CLI, unhide, refusals."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from propulse import main as entry
from propulse import observability
from propulse.adapters.store import (
    StoreCriteria,
    StoreHiddenOffers,
    StoreOffers,
    StoreScores,
    StoreSessions,
    run_migrations,
    sweep_digest_chrome,
)
from propulse.api import app as app_module
from propulse.api.app import create_app
from propulse.api.offer_client import OfferClient
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.generation import GenerationService
from propulse.pipeline.hidden_offers import UNHIDDEN_EVENT, HiddenOfferService
from propulse.pipeline.manual_offer import CHROME_SUSPECT_EVENT, ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.ports.errors import OfferHidden
from tests.fixtures.cv.fakes import RecordingSink

AT = datetime(2026, 10, 5, 3, 0, tzinfo=UTC)
GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
BROADEN = "Élargissez votre recherche"
RECOMMENDED = "Recommandations basées sur votre activité"
TEXT = "Concevoir des plateformes de donnees et d'IA generative pour des clients. " * 6


def _raw(native_id: str, title: str, company: str) -> RawOffer:
    return RawOffer(
        source=LINKEDIN_SOURCE,
        native_id=native_id,
        title=title,
        company=company,
        location="Paris",
        listing_url=f"https://www.linkedin.com/jobs/view/{native_id}/",
        snippet=f"{title} · {company} · Paris",
    )


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The Offer routes on a migrated store holding one real Offer and one swept chrome one."""

    def __init__(self, engine: Engine) -> None:
        run_migrations(engine)
        sessions = StoreSessions(engine)
        offers = StoreOffers(sessions, clock=lambda: AT)
        self.real = offers.add(
            _raw("101", "Architecte A", "Adventure Works"),
            hydration="snippet_only",
            description=None,
        ).offer
        self.chrome = offers.add(
            _raw("102", BROADEN, RECOMMENDED), hydration="snippet_only", description=None
        ).offer
        sweep_digest_chrome(sessions, clock=lambda: AT)
        self.manual = ManualOfferService(offers)
        self.hidden = HiddenOfferService(StoreHiddenOffers(sessions), self.manual.get)
        scoring = OfferScoring(
            offers,
            StoreScores(sessions),
            StoreCriteria(sessions),
            cast(Any, lambda offer, force=False: pytest.fail("no Offer is scored")),
            threshold=50,
        )
        self.app: FastAPI = create_app(
            lambda: GREEN,
            offers=self.manual,
            scoring=scoring,
            criteria=scoring,
            hidden_offers=self.hidden,
            ttl=0,
        )
        self.client = TestClient(self.app, headers=CLI)


@pytest.fixture
def rig(make_engine: Callable[..., Engine], monkeypatch: pytest.MonkeyPatch) -> Rig:
    monkeypatch.setattr(app_module, "TEST_HOSTS", ("testserver",))
    return Rig(make_engine())


def _numbers(body: dict[str, Any]) -> list[int]:
    return [item["display_no"] for item in body["data"]]


def test_the_http_morning_list_leaves_the_hidden_offer_out_and_counts_it(rig: Rig) -> None:
    for query in ("", "?all=true"):
        body = rig.client.get(f"/api/offers{query}").json()

        assert _numbers(body) == [rig.real.display_no]
        assert body["meta"] == {"hidden": 0, "chrome_hidden": 1}
        assert all(item["is_hidden"] is False for item in body["data"])


def test_the_hidden_listing_shows_only_the_hidden_offers(rig: Rig) -> None:
    body = rig.client.get("/api/offers?hidden=true").json()

    assert _numbers(body) == [rig.chrome.display_no]
    assert body["data"][0]["is_hidden"] is True
    assert "description" not in body["data"][0]
    refused = rig.client.get("/api/offers?hidden=maybe")
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "invalid_input")


def test_the_deep_link_still_serves_a_hidden_offer_saying_so(rig: Rig) -> None:
    body = rig.client.get(f"/api/offers/{rig.chrome.display_no}").json()

    assert (body["ok"], body["data"]["is_hidden"]) == (True, True)


def test_unhide_is_guarded_then_shows_the_offer_again_once(rig: Rig, sink: RecordingSink) -> None:
    path = f"/api/offers/{rig.chrome.display_no}/unhide"
    refused = TestClient(rig.app).post(path)
    assert refused.status_code == 403

    shown = rig.client.post(path).json()
    again = rig.client.post(path).json()

    assert (shown["data"]["is_hidden"], again["data"]["is_hidden"]) == (False, False)
    [event] = sink.by_event(UNHIDDEN_EVENT)  # the second unhide wrote nothing
    assert (event.actor, event.offer_id) == ("bruno", rig.chrome.id)
    body = rig.client.get("/api/offers").json()
    assert sorted(_numbers(body)) == [rig.real.display_no, rig.chrome.display_no]
    assert body["meta"]["chrome_hidden"] == 0
    bad = rig.client.post("/api/offers/x/unhide")
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "invalid_input")


def test_a_hidden_offer_cannot_be_hydrated_until_unhidden(rig: Rig) -> None:
    path = f"/api/offers/{rig.chrome.display_no}/hydrate"

    refused = rig.client.post(path, json={"text": TEXT})

    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "offer_hidden")
    assert f"offer unhide {rig.chrome.display_no}" in refused.json()["error"]["message"]
    rig.client.post(f"/api/offers/{rig.chrome.display_no}/unhide")
    assert rig.client.post(path, json={"text": TEXT}).status_code == 200


def test_a_manual_add_of_chrome_only_is_refused_and_one_chrome_field_warns(
    rig: Rig, sink: RecordingSink
) -> None:
    add = {"url": "https://jobs.example.test/1", "location": "Paris", "text": TEXT}

    refused = rig.client.post(
        "/api/offers", json={**add, "title": "Jobs for you", "company": "Recommended for you"}
    )
    created = rig.client.post(
        "/api/offers", json={**add, "title": "Architecte B", "company": RECOMMENDED}
    )

    assert (refused.status_code, refused.json()["error"]["code"]) == (
        422,
        "offer_is_digest_chrome",
    )
    assert created.status_code == 201
    [warned] = sink.by_event(CHROME_SUSPECT_EVENT)
    assert (warned.level, warned.payload["field"]) == ("warning", "company")
    assert RECOMMENDED not in str(warned.payload)


def test_the_cli_list_leaves_the_hidden_offer_out_and_says_how_to_see_it(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    def client() -> OfferClient:
        return OfferClient(TestClient(rig.app))

    assert entry.main(argv=["offer", "list"], offer_client=client) == 0
    listed = capsys.readouterr().out
    assert entry.main(argv=["offer", "list", "--hidden"], offer_client=client) == 0
    hidden = capsys.readouterr().out
    assert (
        entry.main(argv=["offer", "unhide", str(rig.chrome.display_no)], offer_client=client) == 0
    )
    capsys.readouterr()

    assert "Architecte A" in listed and BROADEN not in listed
    assert "1 hidden as lines of a digest's layout" in listed
    assert "offer list --hidden" in listed
    assert BROADEN in hidden and "Architecte A" not in hidden
    assert rig.hidden.chrome_hidden_count() == 0


def test_generation_is_refused_for_a_hidden_offer(rig: Rig) -> None:
    hidden = rig.manual.get(rig.chrome.id)
    service = GenerationService(
        lambda ref: hidden,
        cast(Any, lambda offer: pytest.fail("no precondition is read")),
        cast(Any, None),
        cast(Any, None),
    )

    with pytest.raises(OfferHidden, match="offer unhide"):
        service.start(rig.chrome.display_no)


def test_the_hidden_offer_keeps_its_id(rig: Rig) -> None:
    found: Offer = rig.manual.get(rig.chrome.display_no)

    assert (found.id, found.is_hidden) == (UUID(str(rig.chrome.id)), True)
