"""Story 8.6b: a pasted apply URL's proposal and its one-click declaration, over HTTP."""

from collections.abc import Iterator
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from propulse.adapters.careers import read_posting
from propulse.api.app import create_app
from propulse.domain.employers import Employer, EmployerRegistry
from propulse.domain.offers import LINKEDIN_SOURCE, RawOffer
from propulse.domain.postings import PostingRead
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.posting_url import PostingUrlReader, RunHook
from propulse.pipeline.registry import LiveRegistry
from propulse.pipeline.registry_proposals import RegistryProposals
from propulse.pipeline.url_proposals import UrlProposals
from scripts.export_openapi import build_schema
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.registry import MemoryEmployerRegistry
from tests.fixtures.resolution import (
    THALES,
    FakeFetcher,
    MemoryCareersHealth,
    MemoryPostingMatches,
)
from tests.unit.adapters.careers.readers import FIXTURES, FakeRun

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
SECRET = b"\x0b" * 32
HOST = "jobs.totalenergies.com"
URL = f"https://{HOST}/fr_FR/careers/JobDetail/Architecte-Solution/71234"
SITEMAP = f"https://{HOST}/sitemap_jobs.xml"
PROPOSAL_PATH = "/api/employers/url-proposal/preview"
ACCEPT_PATH = "/api/employers/url-proposal/accept"
HYDRATE_PATH = "/api/offers/1/hydrate"


class Rig:
    """The app over the URL proposals, the registry proposals and the Offer routes."""

    def __init__(
        self, sitemaps: tuple[str, ...] = (SITEMAP,), company: str = "TotalEnergies"
    ) -> None:
        self.store = MemoryEmployerRegistry()
        self.live = LiveRegistry(EmployerRegistry((THALES,)), self.store, lambda: SECRET)
        self.offers = MemoryOffers()
        self.offer = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id="1",
                title="Architecte Solution",
                company=company,
                location="Paris",
                listing_url="https://www.linkedin.com/jobs/view/1",
                snippet="Architecte Solution · Paris",
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        page = (FIXTURES / "postings" / "phenom_job.html").read_bytes()
        self.run = FakeRun(pages={URL: page}, sitemaps={HOST: sitemaps})
        self.fetcher = FakeFetcher(self.run)
        self.reader = PostingUrlReader(
            self.live.current, self.fetcher, read_posting, new_nonce=lambda: UUID(int=1)
        )
        self.manual = ManualOfferService(self.offers, read_url=self.reader.read)
        self.health = MemoryCareersHealth()
        self.urls = UrlProposals(
            self.store,
            self.live.merged,
            self.live.strict,
            self.manual.get,
            secret=lambda: SECRET,
            health=self.health,
            read=self.read_entry,
            hydrate=self.manual.hydrate_read,
            invalidate=self.live.invalidate,
        )
        proposals = RegistryProposals(
            self.store,
            self.live.merged,
            self.live.strict,
            self.offers.list,
            self.manual.get,
            decisions=MemoryPostingMatches(),
            secret=lambda: SECRET,
            invalidate=self.live.invalidate,
        )
        self.app = create_app(
            lambda: GREEN,
            offers=self.manual,
            registry_proposals=proposals,
            url_proposals=self.urls,
            ttl=0,
        )

    def read_entry(self, offer_id: UUID, entry: Employer, url: str, hook: RunHook) -> PostingRead:
        return self.reader.read_entry(offer_id, entry, url, before=hook)


@pytest.fixture
def rig() -> Rig:
    return Rig()


@pytest.fixture
def client(rig: Rig) -> Iterator[TestClient]:
    with TestClient(rig.app, headers=APP) as test_client:
        yield test_client


def test_the_paste_refusal_now_names_an_undeclared_host(client: TestClient, rig: Rig) -> None:
    answer = client.post(HYDRATE_PATH, json={"apply_url": URL})

    assert answer.status_code == 422
    assert answer.json()["error"]["code"] == "apply_url_undeclared"
    assert rig.fetcher.keys == []


def test_the_proposal_is_read_without_any_request(client: TestClient, rig: Rig) -> None:
    answer = client.post(PROPOSAL_PATH, json={"offer": 1, "url": URL})

    assert answer.status_code == 200
    assert answer.json()["data"] == {
        "url": URL,
        "employer": "TotalEnergies",
        "kind": "generic",
        "host": HOST,
        "tenant": None,
        "site": None,
        "board": None,
        "reads_now": True,
        "reverses": None,
    }
    assert answer.headers["Cache-Control"] == "no-store"
    assert rig.fetcher.keys == []


def test_declare_and_read_answers_the_offer_read_and_its_entry(
    client: TestClient, rig: Rig
) -> None:
    answer = client.post(ACCEPT_PATH, json={"offer": 1, "url": URL})

    assert answer.status_code == 200
    data = answer.json()["data"]
    assert (data["confirmed"], data["sitemaps"], data["degraded"]) == (True, 1, False)
    assert (data["sitemaps_unknown"], data["cause"], data["reverses"]) == (False, None, None)
    (entry,) = data["state"]["accepted"]
    assert (entry["id"], entry["provenance"], entry["host"]) == (data["entry_id"], "url", HOST)
    assert entry["kind"] == "generic"
    assert rig.manual.get(1).hydration == "driven"
    assert rig.run.robots_asked == [HOST]


def test_a_host_without_sitemap_answers_degraded() -> None:
    rig = Rig(sitemaps=())
    with TestClient(rig.app, headers=APP) as client:
        data = client.post(ACCEPT_PATH, json={"offer": 1, "url": URL}).json()["data"]

    assert (data["confirmed"], data["sitemaps"], data["degraded"]) == (True, 0, True)
    assert data["cause"] == "no_sitemap_in_robots"


@pytest.mark.parametrize(
    ("url", "status", "code"),
    [
        ("https://www.linkedin.com/jobs/view/4012345678", 422, "url_not_proposable"),
        ("https://192.168.0.4/job", 422, "url_not_proposable"),
        ("https://careers.thalesgroup.com/fr/fr/job/R1", 409, "employer_already_declared"),
    ],
)
def test_a_url_that_proposes_nothing_is_refused_by_name(
    url: str, status: int, code: str, client: TestClient, rig: Rig
) -> None:
    for answer in (
        client.post(PROPOSAL_PATH, json={"offer": 1, "url": url}),
        client.post(ACCEPT_PATH, json={"offer": 1, "url": url}),
    ):
        assert (answer.status_code, answer.json()["error"]["code"]) == (status, code)
    assert rig.store.stored_declarations == []
    assert rig.fetcher.keys == []


def test_the_linkedin_refusal_names_linkedin(client: TestClient) -> None:
    answer = client.post(
        PROPOSAL_PATH, json={"offer": 1, "url": "https://fr.linkedin.com/jobs/view/1"}
    )

    assert "linkedin.com is a job board" in answer.json()["error"]["message"]


@pytest.mark.parametrize(
    "body",
    [{}, {"offer": "x", "url": URL}, {"offer": 0, "url": URL}, {"offer": 1, "url": ""}],
)
def test_a_malformed_proposal_read_is_invalid_input(
    body: dict[str, object], client: TestClient
) -> None:
    answer = client.post(PROPOSAL_PATH, json=body)

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "invalid_input")


@pytest.mark.parametrize(
    "body",
    [{}, {"offer": 1}, {"url": URL}, {"offer": "1", "url": URL}, {"offer": 1, "url": URL, "x": 1}],
)
def test_a_malformed_acceptance_is_invalid_input(
    body: dict[str, object], client: TestClient, rig: Rig
) -> None:
    answer = client.post(ACCEPT_PATH, json=body)

    assert (answer.status_code, answer.json()["error"]["code"]) == (422, "invalid_input")
    assert rig.store.stored_declarations == []


def test_an_unknown_offer_is_not_found(client: TestClient) -> None:
    answer = client.post(ACCEPT_PATH, json={"offer": 99, "url": URL})

    assert (answer.status_code, answer.json()["error"]["code"]) == (404, "offer_not_found")


def test_the_acceptance_requires_the_guard(rig: Rig) -> None:
    with TestClient(rig.app) as client:
        answer = client.post(ACCEPT_PATH, json={"offer": 1, "url": URL})

    assert answer.status_code == 403
    assert rig.store.stored_declarations == []


def test_the_schema_names_the_two_url_routes() -> None:
    paths = build_schema()["paths"]

    assert "post" in paths[PROPOSAL_PATH]
    assert "post" in paths[ACCEPT_PATH]


def test_the_proposal_read_requires_the_guard_and_keeps_the_url_out_of_the_path(rig: Rig) -> None:
    with TestClient(rig.app) as client:
        answer = client.post(PROPOSAL_PATH, json={"offer": 1, "url": URL})

    assert answer.status_code == 403
    assert "?" not in PROPOSAL_PATH


def test_url_proposals_without_the_registry_proposals_are_refused(rig: Rig) -> None:
    with pytest.raises(ValueError, match="registry_proposals"):
        create_app(lambda: GREEN, url_proposals=rig.urls, ttl=0)
