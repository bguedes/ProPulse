"""Story 8.4a: the top candidate's posting is read right after a resolution finds it."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.domain.careers import FetchStatus
from propulse.domain.employers import Employer
from propulse.domain.offers import Offer
from propulse.domain.posting_match import Decision, NewMatchDecision
from propulse.domain.postings import (
    PostingRead,
    ReadStatus,
    posting_read_run_key,
    read_unreachable,
)
from propulse.domain.resolution import Candidate, ResolutionStatus
from propulse.pipeline.resolution import POSTING_READ_EVENT, ResolutionWorker, ResolveStage
from propulse.ports.careers import CareersRun
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.resolution import (
    REGISTRY,
    THALES_APPLY,
    THALES_DESCRIPTION,
    THALES_PAGE,
    THALES_POSTING,
    THALES_SITEMAP,
    FakeFetcher,
    MemoryPostingMatches,
    MemoryPostingReads,
    MemoryResolutions,
    thales_run,
    urlset,
)
from tests.unit.adapters.careers.readers import FakeRun, failed

OFFER_ID = UUID("01920000-0000-7000-8000-0000000000aa")
READ_AT = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)  # MemoryPostingReads' read_at


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _offer(title: str = "Architecte IA H/F") -> Offer:
    return Offer(
        id=OFFER_ID,
        display_no=1,
        source="linkedin",
        native_id="1",
        title=title,
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/1",
        snippet="text",
        fingerprint="0" * 16,
        hydration="snippet_only",
        first_seen_at="2026-10-02T06:00:00.000Z",
    )


class Rig:
    """A stage over memory stores and a scripted Thales run; reading wired or not."""

    def __init__(self, *, reading: bool = True) -> None:
        self.fetcher = FakeFetcher(thales_run())
        self.resolutions = MemoryResolutions()
        self.postings = MemoryPostingReads()
        self.decisions = MemoryPostingMatches()
        self.now = READ_AT
        self.reading = reading

    def stage(
        self, read: Callable[[CareersRun, Employer, Candidate], PostingRead] = read_posting
    ) -> ResolveStage:
        return ResolveStage(
            REGISTRY,
            self.fetcher,
            self.resolutions,
            index=index_employer,
            search=search_workday,
            postings=self.postings if self.reading else None,
            read=read if self.reading else None,
            decisions=self.decisions,
            now=lambda: self.now,
        )


def test_a_resolution_with_candidates_reads_the_top_one_in_the_same_run(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    offer = _offer()

    attempt = rig.stage().run(offer)

    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert rig.fetcher.keys == [attempt.run_key]  # one run: the index and the read
    assert rig.fetcher.script.reads[-1] == THALES_POSTING
    [stored] = rig.postings.reads
    assert (stored.offer_id, stored.run_key, stored.rank) == (offer.id, attempt.run_key, 1)
    assert (stored.read.status, stored.read.description, stored.read.apply_url) == (
        ReadStatus.OK,
        THALES_DESCRIPTION,
        THALES_APPLY,
    )
    assert offer.hydration == "snippet_only"
    assert offer.description is None
    assert offer.apply_url is None
    [entry] = sink.by_event(POSTING_READ_EVENT)
    assert entry.status == "ok"
    assert entry.offer_id == offer.id
    assert entry.payload["host"] == "careers.thalesgroup.com"
    assert entry.payload["description_length"] == len(THALES_DESCRIPTION)
    assert entry.payload["rank"] == 1
    assert "description_hash" in entry.payload


def test_the_posting_text_is_never_emitted(sink: RecordingSink) -> None:
    Rig().stage().run(_offer())

    dumped = sink.dumps()
    assert "Rejoignez" not in dumped
    assert "RAG" not in dumped
    assert "Architecte" not in dumped


def test_an_attempt_without_candidates_reads_nothing(sink: RecordingSink) -> None:
    rig = Rig()

    attempt = rig.stage().run(_offer(title="Directeur Financier Groupe"))

    assert attempt is not None
    assert attempt.status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE
    assert rig.postings.reads == []
    assert THALES_POSTING not in rig.fetcher.script.reads
    assert sink.by_event(POSTING_READ_EVENT) == []


def test_a_short_circuited_attempt_is_read_in_a_run_of_its_own(sink: RecordingSink) -> None:
    rig = Rig(reading=False)
    attempt = rig.stage().run(_offer())  # resolved before 8.4a: no read
    assert attempt is not None
    assert rig.postings.reads == []
    rig.reading = True

    assert rig.stage().run(_offer()) is None

    assert rig.fetcher.keys == [attempt.run_key, posting_read_run_key(attempt.run_key)]
    [stored] = rig.postings.reads
    assert stored.run_key == attempt.run_key
    assert stored.read.status is ReadStatus.OK
    assert len(rig.resolutions.attempts) == 1


def test_an_already_read_candidate_sends_nothing_and_writes_nothing(sink: RecordingSink) -> None:
    rig = Rig()
    rig.stage().run(_offer())
    reads = list(rig.fetcher.script.reads)

    assert rig.stage().run(_offer()) is None

    assert len(rig.fetcher.keys) == 1
    assert rig.fetcher.script.reads == reads
    assert len(rig.postings.reads) == 1


def test_an_unreachable_read_is_retried_after_the_delay_and_not_before(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.fetcher.script.pages[THALES_POSTING] = failed(THALES_POSTING, FetchStatus.NETWORK_ERROR)
    attempt = rig.stage().run(_offer())
    assert attempt is not None
    [first] = rig.postings.reads
    assert (first.read.status, first.read.cause) == (ReadStatus.UNREACHABLE, "network_error")
    rig.fetcher.script = thales_run()

    rig.now = READ_AT + timedelta(hours=5, minutes=59)
    rig.stage().run(_offer())
    assert len(rig.postings.reads) == 1
    assert len(rig.fetcher.keys) == 1

    rig.now = READ_AT + timedelta(hours=6, minutes=1)
    rig.stage().run(_offer())
    assert [r.read.status for r in rig.postings.reads] == [ReadStatus.UNREACHABLE, ReadStatus.OK]
    assert rig.fetcher.keys[-1] == posting_read_run_key(attempt.run_key)


@pytest.mark.parametrize(
    "page",
    [
        b"<html>no json-ld</html>",
        b'<script type="application/ld+json">{"@type": "JobPosting"}</script>',
    ],
)
def test_an_unparseable_or_empty_read_is_not_retried(page: bytes, sink: RecordingSink) -> None:
    rig = Rig()
    rig.fetcher.script.pages[THALES_POSTING] = page
    rig.stage().run(_offer())
    [first] = rig.postings.reads
    assert first.read.status in {ReadStatus.UNPARSEABLE, ReadStatus.EMPTY_DESCRIPTION}

    rig.now = READ_AT + timedelta(days=2)
    rig.stage().run(_offer())

    assert len(rig.postings.reads) == 1
    assert len(rig.fetcher.keys) == 1


def test_a_short_circuit_on_an_older_attempt_reads_nothing(sink: RecordingSink) -> None:
    rig = Rig(reading=False)
    first = rig.stage().run(_offer())
    rig.stage().run(_offer(title="Architecte Cloud"))  # a later attempt, other inputs
    rig.reading = True

    assert first is not None
    assert rig.stage().run(_offer()) is None  # its run key exists, but it is not the latest

    assert rig.postings.reads == []


def test_only_the_top_candidate_is_read(sink: RecordingSink) -> None:
    rig = Rig()
    seen: list[int] = []

    def reader(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
        seen.append(candidate.rank)
        return read_posting(run, employer, candidate)

    rig.stage(reader).run(_offer())

    assert seen == [1]


def test_without_reading_wired_nothing_is_read(sink: RecordingSink) -> None:
    rig = Rig(reading=False)

    rig.stage().run(_offer())
    rig.stage().run(_offer())

    assert THALES_POSTING not in rig.fetcher.script.reads
    assert len(rig.fetcher.keys) == 1


def test_a_raising_reader_reaches_the_worker_and_the_attempt_stays(sink: RecordingSink) -> None:
    rig = Rig()

    def broken(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
        raise RuntimeError("reader bug")

    worker = ResolutionWorker(rig.stage(broken).run, REGISTRY, threshold=0)
    worker._put(_offer())  # noqa: SLF001 - straight to the queue, no score needed

    assert worker.run_pending() == 1

    assert len(rig.resolutions.attempts) == 1
    assert rig.postings.reads == []
    assert len(sink.by_event("offer.resolve_failed")) == 1


def test_a_failed_read_emits_its_cause_and_no_hash(sink: RecordingSink) -> None:
    rig = Rig()

    def reader(run: CareersRun, employer: Employer, candidate: Candidate) -> PostingRead:
        return PostingRead(candidate.url, ReadStatus.UNPARSEABLE, cause="no_posting_id")

    assert rig.stage(reader).run(_offer()) is not None

    [entry] = sink.by_event(POSTING_READ_EVENT)
    assert entry.status == "unparseable"
    assert entry.payload["cause"] == "no_posting_id"
    assert entry.payload["description_length"] == 0
    assert "description_hash" not in entry.payload


def test_a_retry_keyed_attempt_whose_read_failed_is_read_again_after_the_delay(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.fetcher.script = FakeRun()  # every read is a 404: employer_unreachable
    unreachable = rig.stage().run(_offer())
    assert unreachable is not None
    assert unreachable.status is ResolutionStatus.EMPLOYER_UNREACHABLE

    retried_at = READ_AT + timedelta(hours=7)
    rig.now = retried_at
    rig.postings.read_at = "2026-10-02T13:00:00.000Z"  # retried_at
    rig.fetcher.script = thales_run()
    rig.fetcher.script.pages[THALES_POSTING] = failed(THALES_POSTING, FetchStatus.NETWORK_ERROR)
    found = rig.stage().run(_offer())
    assert found is not None
    assert found.status is ResolutionStatus.CANDIDATES_FOUND
    assert found.run_key != unreachable.run_key  # keyed as a retry
    assert [r.read.status for r in rig.postings.reads] == [ReadStatus.UNREACHABLE]
    rig.fetcher.script = thales_run()

    rig.now = retried_at + timedelta(hours=5, minutes=59)
    assert rig.stage().run(_offer()) is None
    assert len(rig.postings.reads) == 1

    rig.now = retried_at + timedelta(hours=6, minutes=1)
    assert rig.stage().run(_offer()) is None

    assert [r.read.status for r in rig.postings.reads] == [ReadStatus.UNREACHABLE, ReadStatus.OK]
    assert rig.postings.reads[-1].run_key == found.run_key
    assert rig.fetcher.keys[-1] == posting_read_run_key(found.run_key)
    assert len(rig.resolutions.attempts) == 2


# --------------------------------------------- story 8.4b: the first undecided candidate is read

SECOND = "https://careers.thalesgroup.com/fr/fr/job/R0281299/Architecte-IA-Senior"


def _two_candidates(rig: Rig) -> None:
    rig.fetcher.script.pages[THALES_SITEMAP] = urlset(THALES_POSTING, SECOND)
    rig.fetcher.script.pages[SECOND] = THALES_PAGE


def test_a_new_attempt_whose_top_url_was_rejected_reads_rank_two(sink: RecordingSink) -> None:
    rig = Rig()
    _two_candidates(rig)
    rig.decisions.add(
        NewMatchDecision(OFFER_ID, THALES_POSTING, 1, "f" * 16, Decision.REJECTED, "bruno")
    )

    attempt = rig.stage().run(_offer())

    assert attempt is not None
    assert [c.url for c in attempt.candidates] == [THALES_POSTING, SECOND]
    [stored] = rig.postings.reads
    assert (stored.rank, stored.read.url, stored.read.status) == (2, SECOND, ReadStatus.OK)
    assert THALES_POSTING not in rig.fetcher.script.reads


def test_an_unreachable_rank_two_left_by_a_rejection_is_retried_after_the_delay(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    _two_candidates(rig)
    attempt = rig.stage().run(_offer())
    assert attempt is not None
    rig.decisions.add(
        NewMatchDecision(OFFER_ID, THALES_POSTING, 1, attempt.run_key, Decision.REJECTED, "bruno")
    )
    rig.postings.add(OFFER_ID, attempt.run_key, 2, read_unreachable(SECOND, "network_error"))

    rig.now = READ_AT + timedelta(hours=5, minutes=59)
    rig.stage().run(_offer())
    assert len(rig.fetcher.keys) == 1

    rig.now = READ_AT + timedelta(hours=6, minutes=1)
    rig.stage().run(_offer())
    assert rig.fetcher.keys[-1] == posting_read_run_key(attempt.run_key)
    last = rig.postings.reads[-1]
    assert (last.rank, last.read.status) == (2, ReadStatus.OK)


def test_every_candidate_decided_reads_nothing(sink: RecordingSink) -> None:
    rig = Rig()
    attempt = rig.stage().run(_offer())
    assert attempt is not None
    rig.postings.reads.clear()
    rig.decisions.add(
        NewMatchDecision(OFFER_ID, THALES_POSTING, 1, attempt.run_key, Decision.REJECTED, "bruno")
    )

    assert rig.stage().run(_offer()) is None
    assert len(rig.fetcher.keys) == 1
    assert rig.postings.reads == []
