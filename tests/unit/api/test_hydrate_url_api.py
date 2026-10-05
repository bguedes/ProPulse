"""Story 8.4c through the API and the CLI: a pasted apply URL alone, read for the user."""

import argparse
import io
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from propulse import main as entry
from propulse import observability
from propulse.adapters.careers import read_posting
from propulse.api.app import create_app
from propulse.api.offer_cli import run_offer, stdin_is_terminal
from propulse.api.offer_client import OfferClient
from propulse.domain.careers import FetchResult, FetchStatus
from propulse.domain.employers import EmployerRegistry
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.manual_offer import HYDRATED_EVENT, ManualOfferService
from propulse.pipeline.posting_url import PostingUrlReader
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import (
    THALES,
    THALES_DESCRIPTION,
    THALES_PAGE,
    THALES_POSTING,
    FakeFetcher,
)
from tests.unit.adapters.careers.readers import FakeRun

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
CLI = {"X-ProPulse-Client": "cli"}
APP = {"X-ProPulse-Client": "app", "Sec-Fetch-Site": "same-origin"}
TEXT = "PROPULSE-URL-API-31f0: the pasted posting."
PATH = "/api/offers/1/hydrate"


class Rig:
    """An app over a memory store holding digest Offer #1, with a scripted careers run."""

    def __init__(self, pages: dict[str, FetchResult | bytes] | None = None) -> None:
        self.offers = MemoryOffers()
        self.queued: list[Offer] = []
        self.digest = self.offers.add(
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
        self.run = FakeRun(pages=dict(pages or {}))
        self.fetcher = FakeFetcher(self.run)
        reader = PostingUrlReader(EmployerRegistry((THALES,)), self.fetcher, read_posting)
        self.service = ManualOfferService(
            self.offers, on_hydrated=self.queued.append, read_url=reader.read
        )
        self.app = create_app(lambda: GREEN, offers=self.service, ttl=0)


@pytest.fixture(autouse=True)
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def test_a_url_alone_hydrates_the_offer_driven_from_the_app(sink: RecordingSink) -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    with TestClient(rig.app, headers=APP) as client:
        response = client.post(PATH, json={"text": "", "apply_url": THALES_POSTING})
        detail = client.get("/api/offers/1").json()["data"]

    assert response.status_code == 200
    data = response.json()["data"]
    assert (data["previous_hydration"], data["application_created"]) == ("snippet_only", True)
    assert data["offer"]["hydration"] == "driven"
    assert data["offer"]["description"] == THALES_DESCRIPTION
    assert data["offer"]["apply_url"] == THALES_POSTING
    assert detail["hydration"] == "driven"
    assert [queued.id for queued in rig.queued] == [rig.digest.id]
    assert sink.by_event(HYDRATED_EVENT)[0].payload["source"] == "careers_url"


def test_an_absent_text_reads_the_url_too() -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    with TestClient(rig.app, headers=CLI) as client:
        response = client.post(PATH, json={"apply_url": THALES_POSTING})

    assert response.status_code == 200
    assert response.json()["data"]["offer"]["hydration"] == "driven"


def test_text_given_is_a_paste_with_zero_requests() -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    with TestClient(rig.app, headers=CLI) as client:
        response = client.post(PATH, json={"text": TEXT, "apply_url": THALES_POSTING})

    assert response.status_code == 200
    assert response.json()["data"]["offer"]["hydration"] == "pasted"
    assert rig.run.reads == []
    assert rig.fetcher.keys == []


@pytest.mark.parametrize(
    ("url", "pages", "code", "message", "requests"),
    [
        (
            "https://careers.unknown.com/job/1",
            {},
            "apply_url_undeclared",
            "careers.unknown.com is not declared: declare it to read this posting, or paste its "
            "text.",
            0,
        ),
        (
            "https://www.linkedin.com/jobs/view/4012345678",
            {},
            "apply_url_not_readable",
            "ProPulse can't read www.linkedin.com: paste the posting text too.",
            0,
        ),
        (
            THALES_POSTING,
            {THALES_POSTING: FetchResult(THALES_POSTING, FetchStatus.ROBOTS_DISALLOWED)},
            "posting_unreadable",
            "Couldn't read the posting at careers.thalesgroup.com: paste its text.",
            1,
        ),
        (
            THALES_POSTING,
            {},
            "posting_unreadable",
            "Couldn't read the posting at careers.thalesgroup.com: paste its text.",
            1,
        ),
    ],
    ids=["unknown-host", "linkedin", "robots", "404"],
)
def test_a_refusal_is_422_and_writes_nothing(  # noqa: PLR0913 - one matrix row
    url: str,
    pages: dict[str, FetchResult | bytes],
    code: str,
    message: str,
    requests: int,
    sink: RecordingSink,
) -> None:
    rig = Rig(pages)

    with TestClient(rig.app, headers=CLI) as client:
        response = client.post(PATH, json={"text": "  ", "apply_url": url})

    assert response.status_code == 422
    assert response.json()["error"] == {"code": code, "message": message}
    assert rig.offers.get(rig.digest.id) == rig.digest
    assert rig.offers.applications == {}
    assert rig.queued == []
    assert sink.by_event(HYDRATED_EVENT) == []
    assert len(rig.fetcher.keys) == requests


def test_blank_text_and_blank_url_are_invalid_input_on_text() -> None:
    rig = Rig()

    with TestClient(rig.app, headers=CLI) as client:
        response = client.post(PATH, json={"text": "", "apply_url": " "})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "invalid_input"
    assert error["message"].startswith("text: ")
    assert rig.fetcher.keys == []


# --------------------------------------------------------------------------- the CLI


def _cli(rig: Rig, argv: list[str], monkeypatch: pytest.MonkeyPatch, stdin: bytes = b"") -> int:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin), encoding="utf-8"))
    return entry.main(argv=argv, offer_client=lambda: OfferClient(TestClient(rig.app)))


def test_the_cli_reads_a_url_alone_on_empty_stdin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    code = _cli(rig, ["offer", "hydrate", "1", "--apply-url", THALES_POSTING], monkeypatch)

    assert code == 0
    assert "Offer #1 hydrated" in capsys.readouterr().out
    assert rig.offers.get(rig.digest.id).hydration == "driven"  # type: ignore[union-attr]


def test_the_cli_names_an_unreadable_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rig = Rig()
    argv = ["offer", "hydrate", "1", "--apply-url", "https://careers.unknown.com/job/1"]

    assert _cli(rig, argv, monkeypatch) == 1
    assert capsys.readouterr().err.startswith(
        "apply_url_undeclared: careers.unknown.com is not declared"
    )


def test_on_a_terminal_a_url_alone_reads_no_stdin(capsys: pytest.CaptureFixture[str]) -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})
    args = argparse.Namespace(offer_command="hydrate", ref=1, apply_url=THALES_POSTING)

    def keyboard(limit: int) -> bytes:
        raise AssertionError("stdin must not be read")

    code = run_offer(
        args, lambda: OfferClient(TestClient(rig.app)), read=keyboard, is_terminal=lambda: True
    )

    assert code == 0
    assert rig.offers.get(rig.digest.id).hydration == "driven"  # type: ignore[union-attr]


def test_on_a_terminal_without_a_url_the_text_is_still_read() -> None:
    rig = Rig()
    args = argparse.Namespace(offer_command="hydrate", ref=1, apply_url=None)
    asked: list[int] = []

    def keyboard(limit: int) -> bytes:
        asked.append(limit)
        return TEXT.encode()

    code = run_offer(
        args, lambda: OfferClient(TestClient(rig.app)), read=keyboard, is_terminal=lambda: True
    )

    assert (code, len(asked)) == (0, 1)
    assert rig.offers.get(rig.digest.id).hydration == "pasted"  # type: ignore[union-attr]


def test_the_terminal_check_survives_a_missing_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", None)

    assert stdin_is_terminal() is False
