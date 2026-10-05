"""Story 8.4c: a pasted apply URL, read for the user; the reader and the hydrate service."""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import read_posting
from propulse.domain.adaptation import is_hydrated
from propulse.domain.careers import FetchResult, FetchStatus
from propulse.domain.employers import EmployerRegistry
from propulse.domain.hashing import short_hash
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.postings import PostingRead, read_ok
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionStatus,
)
from propulse.pipeline.manual_offer import HYDRATED_EVENT, ManualOfferService
from propulse.pipeline.posting_match import PostingMatches
from propulse.pipeline.posting_url import URL_READ_EVENT, PostingUrlReader
from propulse.ports.errors import (
    ApplyUrlNotReadable,
    ApplyUrlUndeclared,
    OfferInputInvalid,
    OfferNotFound,
    PostingUnreadable,
)
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import (
    THALES,
    THALES_DESCRIPTION,
    THALES_PAGE,
    THALES_POSTING,
    FakeFetcher,
    MemoryPostingMatches,
    MemoryPostingReads,
    MemoryResolutions,
)
from tests.unit.adapters.careers.readers import ACCENTURE, FIXTURES, FakeRun

POSTINGS = FIXTURES / "postings"
REGISTRY = EmployerRegistry((THALES, ACCENTURE))
TEXT = "PROPULSE-URL-READ-77c3: the pasted posting."
NONCE = UUID(int=42)
WORKDAY_URL = "https://accenture.wd103.myworkdayjobs.com/AccentureCareers/job/Paris/AI-Architect_R1"
WORKDAY_API = (
    "https://accenture.wd103.myworkdayjobs.com/wday/cxs/accenture/AccentureCareers"
    "/job/Paris/AI-Architect_R1"
)
GREENHOUSE_URL = "https://job-boards.greenhouse.io/acme/jobs/4012345"
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4012345"
LEVER_URL = "https://jobs.lever.co/acme/5b1f0e2a-0000-4000-8000-000000000001"
LEVER_API = "https://api.lever.co/v0/postings/acme/5b1f0e2a-0000-4000-8000-000000000001"
ASHBY_JOB = "https://jobs.ashbyhq.com/acme/0d2c6c1e-0000-4000-8000-000000000001"
ASHBY_API = "https://api.ashbyhq.com/posting-api/job-board/acme"


def page(name: str) -> bytes:
    return (POSTINGS / name).read_bytes()


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The hydrate service over a memory store, a digest Thales Offer and a scripted run."""

    def __init__(self, pages: dict[str, FetchResult | bytes] | None = None) -> None:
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
        self.run = FakeRun(pages=dict(pages or {}))
        self.fetcher = FakeFetcher(self.run)
        self.reader = PostingUrlReader(
            REGISTRY, self.fetcher, read_posting, new_nonce=lambda: NONCE
        )
        self.queued: list[Offer] = []
        self.service = ManualOfferService(
            self.offers, on_hydrated=self.queued.append, read_url=self.reader.read
        )

    def current(self) -> Offer:
        return self.service.get(self.offer.id)


# ------------------------------------------------------------------------------- success


def test_a_thales_url_alone_hydrates_the_offer_driven(sink: RecordingSink) -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    done = rig.service.hydrate(rig.offer.display_no, text="", apply_url=f" {THALES_POSTING} ")

    offer = rig.current()
    assert (done.previous, offer.hydration) == ("snippet_only", "driven")
    assert offer.description == THALES_DESCRIPTION
    assert offer.apply_url == THALES_POSTING  # the pasted URL, not the page's own apply URL
    assert is_hydrated(offer)  # generation is allowed
    assert done.application_created
    assert rig.queued == [done.offer]
    assert rig.run.reads == [THALES_POSTING]
    assert len(rig.fetcher.keys) == 1
    assert len(rig.fetcher.keys[0]) == 16
    [hydrated] = sink.by_event(HYDRATED_EVENT)
    assert hydrated.actor == "bruno"
    assert hydrated.input_hash == short_hash(THALES_DESCRIPTION)
    assert hydrated.payload["source"] == "careers_url"
    assert hydrated.payload["hydration"] == "driven"
    [read] = sink.by_event(URL_READ_EVENT)
    assert (read.status, read.payload["host"]) == ("ok", "careers.thalesgroup.com")
    assert read.run_key == rig.fetcher.keys[0]
    assert "Rejoignez" not in repr(sink.entries)


@pytest.mark.parametrize(
    ("url", "pages", "reads"),
    [
        (WORKDAY_URL, {WORKDAY_API: "workday_job.json"}, [WORKDAY_API]),
        (GREENHOUSE_URL, {GREENHOUSE_API: "greenhouse_job.json"}, [GREENHOUSE_API]),
        (LEVER_URL, {LEVER_API: "lever_posting.json"}, [LEVER_API]),
        (f"{ASHBY_JOB}?utm=x", {ASHBY_API: "ashby_board.json"}, [ASHBY_API]),
        (f"{ASHBY_JOB}/application/", {ASHBY_API: "ashby_board.json"}, [ASHBY_API]),
    ],
    ids=["workday", "greenhouse", "lever", "ashby-query", "ashby-application"],
)
def test_each_kind_reads_through_its_documented_source(
    url: str, pages: dict[str, str], reads: list[str]
) -> None:
    rig = Rig({target: page(name) for target, name in pages.items()})

    rig.service.hydrate(rig.offer.id, text=None, apply_url=url)

    offer = rig.current()
    assert offer.hydration == "driven"
    assert offer.apply_url == url
    assert (offer.description or "").strip()
    assert rig.run.reads == reads  # only the API host, never the public board host


def test_a_fetched_offer_is_hydrated_and_its_proposal_is_gone() -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})
    resolutions, reads, decisions = (
        MemoryResolutions(),
        MemoryPostingReads(),
        MemoryPostingMatches(),
    )
    found = "https://careers.thalesgroup.com/fr/fr/job/R9/Autre"
    resolutions.add_attempt(
        NewResolutionAttempt(
            offer_id=rig.offer.id,
            run_key="a" * 16,
            input_hash="0" * 16,
            employer="Thales",
            status=ResolutionStatus.CANDIDATES_FOUND,
            cause=None,
            postings_seen=3,
        ),
        (Candidate(1, "Autre", "Paris", found, 900),),
    )
    reads.add(rig.offer.id, "a" * 16, 1, read_ok(found, "Another posting.", None))
    matches = PostingMatches(
        rig.service.get,
        rig.offers,
        resolutions,
        reads,
        decisions,
        registry=REGISTRY,
        fetcher=rig.fetcher,
        read_rank=lambda *args: None,
    )
    assert matches.proposal(rig.current()) is not None

    rig.service.hydrate(rig.offer.id, text="  ", apply_url=THALES_POSTING)

    assert rig.current().hydration == "driven"
    assert matches.proposal(rig.current()) is None


# ------------------------------------------------------------------------- nothing fetched


def test_text_given_is_todays_paste_with_zero_requests(sink: RecordingSink) -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    done = rig.service.hydrate(rig.offer.id, text=TEXT, apply_url=THALES_POSTING)

    assert (done.offer.hydration, done.offer.description) == ("pasted", TEXT)
    assert rig.run.reads == []
    assert rig.fetcher.keys == []
    assert sink.by_event(URL_READ_EVENT) == []
    assert "source" not in sink.by_event(HYDRATED_EVENT)[0].payload


@pytest.mark.parametrize(
    "url",
    [
        "https://www.linkedin.com/jobs/view/4012345678",
        "http://careers.thalesgroup.com/fr/fr/job/R1",
        "https://192.168.1.20/job/1",
    ],
)
def test_an_unreadable_url_writes_nothing_and_requests_nothing(url: str) -> None:
    rig = Rig()

    with pytest.raises(ApplyUrlNotReadable) as raised:
        rig.service.hydrate(rig.offer.id, text="", apply_url=url)

    host = url.split("/")[2]
    assert not isinstance(raised.value, ApplyUrlUndeclared)  # refused, nothing proposed
    assert str(raised.value) == f"ProPulse can't read {host}: paste the posting text too."
    assert rig.current() == rig.offer
    assert rig.fetcher.keys == []
    assert rig.queued == []


@pytest.mark.parametrize(
    "url",
    [
        "https://careers.unknown.com/job/1",
        "https://hermes.wd3.myworkdayjobs.com/fr-FR/Hermes_Careers/job/Paris/Architecte_R1",
    ],
)
def test_an_undeclared_host_is_proposed_and_requested_nothing(url: str) -> None:
    rig = Rig()

    with pytest.raises(ApplyUrlUndeclared) as raised:
        rig.service.hydrate(rig.offer.id, text="", apply_url=url)

    host = url.split("/")[2]
    assert str(raised.value) == (
        f"{host} is not declared: declare it to read this posting, or paste its text."
    )
    assert rig.current() == rig.offer
    assert rig.fetcher.keys == []  # no run opened: nothing reached the host
    assert rig.run.reads == []


@pytest.mark.parametrize(
    "answer",
    [
        FetchResult(THALES_POSTING, FetchStatus.ROBOTS_DISALLOWED),
        None,  # unscripted: a 404
        b"<html><body>no structured posting</body></html>",
    ],
    ids=["robots", "404", "no-job-posting"],
)
def test_a_failed_read_writes_nothing(
    answer: FetchResult | bytes | None, sink: RecordingSink
) -> None:
    rig = Rig({} if answer is None else {THALES_POSTING: answer})

    with pytest.raises(PostingUnreadable) as raised:
        rig.service.hydrate(rig.offer.id, text="", apply_url=THALES_POSTING)

    assert str(raised.value) == (
        "Couldn't read the posting at careers.thalesgroup.com: paste its text."
    )
    assert rig.current() == rig.offer
    assert rig.offers.applications == {}
    assert rig.queued == []
    assert sink.by_event(HYDRATED_EVENT) == []
    assert len(sink.by_event(URL_READ_EVENT)) == 1


def test_blank_text_and_blank_url_stay_an_error_on_text() -> None:
    rig = Rig()

    with pytest.raises(OfferInputInvalid) as raised:
        rig.service.hydrate(rig.offer.id, text="", apply_url="  ")

    assert raised.value.field == "text"
    assert rig.fetcher.keys == []


def test_a_malformed_url_alone_names_the_url() -> None:
    rig = Rig()

    with pytest.raises(OfferInputInvalid) as raised:
        rig.service.hydrate(rig.offer.id, text="", apply_url="javascript:alert(1)")

    assert raised.value.field == "apply_url"
    assert rig.fetcher.keys == []


def test_an_unknown_offer_is_not_found_before_any_request() -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    with pytest.raises(OfferNotFound):
        rig.service.hydrate(999, text="", apply_url=THALES_POSTING)

    assert rig.fetcher.keys == []


def test_without_a_reader_blank_text_stays_an_error() -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})
    service = ManualOfferService(rig.offers)

    with pytest.raises(OfferInputInvalid) as raised:
        service.hydrate(rig.offer.id, text="", apply_url=THALES_POSTING)

    assert raised.value.field == "text"
    assert rig.run.reads == []


def test_an_offer_gone_after_the_read_is_not_found() -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})
    rig.offers.hydrate = lambda *args, **kwargs: None  # type: ignore[method-assign]

    with pytest.raises(OfferNotFound):
        rig.service.hydrate(rig.offer.id, text="", apply_url=THALES_POSTING)


@pytest.mark.parametrize("where", ["run", "reader"])
def test_a_raising_run_or_reader_is_unreadable_and_emitted(where: str, sink: RecordingSink) -> None:
    rig = Rig({THALES_POSTING: THALES_PAGE})

    def boom(*args: object) -> PostingRead:
        raise RuntimeError("PROPULSE-SECRET-TEXT")

    if where == "run":
        rig.fetcher.run = boom  # type: ignore[method-assign,assignment]
    else:
        rig.reader = PostingUrlReader(REGISTRY, rig.fetcher, boom, new_nonce=lambda: NONCE)
        rig.service = ManualOfferService(rig.offers, read_url=rig.reader.read)

    with pytest.raises(PostingUnreadable) as raised:
        rig.service.hydrate(rig.offer.id, text="", apply_url=THALES_POSTING)

    assert isinstance(raised.value.__cause__, RuntimeError)
    assert rig.current() == rig.offer
    [read] = sink.by_event(URL_READ_EVENT)
    assert (read.status, read.level) == ("raised", "error")
    assert read.payload["error_type"] == "RuntimeError"
    assert read.payload["host"] == "careers.thalesgroup.com"
    assert "PROPULSE-SECRET-TEXT" not in repr(sink.entries)
    assert sink.by_event(HYDRATED_EVENT) == []
