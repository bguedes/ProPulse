"""Resolution's stage and worker (story 8.3b), on a scripted careers run."""

import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from propulse import observability
from propulse.adapters.careers import index_employer, search_workday
from propulse.domain.careers import IndexResult, IndexStatus, PostingRef
from propulse.domain.employers import Employer, EmployerRegistry, entry_hash
from propulse.domain.offers import Offer
from propulse.domain.resolution import ResolutionAttempt, ResolutionStatus, resolution_run_key
from propulse.domain.scoring import OfferScore
from propulse.pipeline.resolution import (
    FAILED_EVENT,
    MAX_FAILURES,
    PARKED_EVENT,
    RESOLVED_EVENT,
    SWEEP_FAILED_EVENT,
    ResolutionWorker,
    ResolveStage,
)
from propulse.pipeline.results import ScoreResult, StageResult
from propulse.pipeline.scoring_worker import HOOK_FAILED_EVENT, ScoringWorker
from propulse.ports.careers import CareersRun
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import (
    REGISTRY,
    THALES,
    THALES_POSTING,
    FakeFetcher,
    MemoryResolutions,
    thales_run,
)
from tests.fixtures.scoring import MemoryScores, new_score
from tests.unit.adapters.careers.readers import ACCENTURE, FakeRun, ok

LATER = datetime(2026, 10, 3, 6, 0, tzinfo=UTC)
"""A day after MemoryResolutions' attempts: any unreachable one is old enough to retry."""
OFFER_ID = UUID("01920000-0000-7000-8000-0000000000aa")
THRESHOLD = 70
SCORABLE_SNIPPET = "Concevoir des architectures RAG et accompagner l'avant-vente. " * 4
"""A snippet with enough text of its own to be scored (quick fix QF-2): a Score decides."""
THIN_SNIPPET = "Architecte IA H/F · Thales · Paris"
"""A LinkedIn digest card's snippet: too little text to score, eligible whatever its Score."""


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def _offer(
    company: str = "Thales",
    title: str = "Architecte IA H/F",
    location: str | None = "Paris",
    offer_id: UUID = OFFER_ID,
    snippet: str = SCORABLE_SNIPPET,
) -> Offer:
    return Offer(
        id=offer_id,
        display_no=1,
        source="linkedin",
        native_id=str(offer_id),
        title=title,
        company=company,
        location=location,
        listing_url="https://www.linkedin.com/jobs/view/1",
        snippet=snippet,
        fingerprint="0" * 16,
        hydration="snippet_only",
        first_seen_at="2026-10-02T06:00:00.000Z",
    )


def _score(offer: Offer, value: int) -> StageResult[OfferScore]:
    stored = MemoryScores().add(new_score(offer.id, score=value))
    return StageResult(status="ok", artifact=stored)


def _stage(
    fetcher: FakeFetcher,
    resolutions: MemoryResolutions,
    registry: EmployerRegistry = REGISTRY,
    now: Callable[[], datetime] = lambda: LATER,
) -> ResolveStage:
    return ResolveStage(
        registry, fetcher, resolutions, index=index_employer, search=search_workday, now=now
    )


# ---------------------------------------------------------------------------- stage


def test_match_found(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(thales_run()), MemoryResolutions()
    offer = _offer()

    attempt = _stage(fetcher, resolutions).run(offer)

    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert attempt.postings_seen == 2
    [candidate] = attempt.candidates
    assert (candidate.similarity, candidate.title, candidate.location, candidate.url) == (
        1000,
        "Architecte IA",
        None,
        THALES_POSTING,
    )
    assert fetcher.keys == [resolution_run_key(offer, entry_hash(THALES))]
    [entry] = sink.by_event(RESOLVED_EVENT)
    assert entry.status == "candidates_found"
    assert entry.run_key == resolution_run_key(offer, entry_hash(THALES))
    assert entry.payload["candidates"] == 1
    assert entry.payload["employer"] == "Thales"


def test_the_offer_text_is_never_emitted(sink: RecordingSink) -> None:
    _stage(FakeFetcher(thales_run()), MemoryResolutions()).run(_offer())

    dumped = sink.dumps()
    assert "Architecte" not in dumped
    assert "Paris" not in dumped


def test_below_the_floor(sink: RecordingSink) -> None:
    resolutions = MemoryResolutions()
    offer = _offer(title="Directeur Financier Groupe")

    attempt = _stage(FakeFetcher(thales_run()), resolutions).run(offer)

    assert attempt is not None
    assert attempt.status is ResolutionStatus.NOT_FOUND_ON_EMPLOYER_SITE
    assert attempt.candidates == ()
    assert offer.hydration == "snippet_only"


def test_not_in_the_registry_sends_nothing(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(thales_run()), MemoryResolutions()

    assert _stage(fetcher, resolutions).run(_offer(company="Databricks")) is None

    assert fetcher.keys == []
    assert fetcher.script.reads == []
    assert resolutions.attempts == []
    assert sink.by_event(RESOLVED_EVENT) == []


def test_an_unreachable_employer(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(FakeRun()), MemoryResolutions()  # every read is a 404

    attempt = _stage(fetcher, resolutions).run(_offer())

    assert attempt is not None
    assert (attempt.status, attempt.cause, attempt.candidates) == (
        ResolutionStatus.EMPLOYER_UNREACHABLE,
        "http_error",
        (),
    )


def test_the_same_inputs_again_fetch_nothing(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(thales_run()), MemoryResolutions()
    stage = _stage(fetcher, resolutions)
    stage.run(_offer())
    reads = list(fetcher.script.reads)

    assert stage.run(_offer()) is None

    assert len(resolutions.attempts) == 1
    assert len(fetcher.keys) == 1
    assert fetcher.script.reads == reads


def test_a_workday_employer_merges_its_sitemaps_and_its_search(sink: RecordingSink) -> None:
    sitemap_posting = PostingRef("Data Architect", "Paris", "https://wd/job/1")
    search_posting = PostingRef("AI Architect", "Paris", "https://wd/job/2")
    calls: list[tuple[str, str]] = []

    def index(run: CareersRun, employer: Employer) -> IndexResult:
        calls.append(("index", employer.name))
        return IndexResult(employer.name, (sitemap_posting,), IndexStatus.OK)

    def search(run: CareersRun, employer: Employer, text: str) -> IndexResult:
        calls.append(("search", text))
        return IndexResult(employer.name, (search_posting, sitemap_posting), IndexStatus.OK)

    registry = EmployerRegistry((ACCENTURE,))
    resolutions = MemoryResolutions()
    stage = ResolveStage(registry, FakeFetcher(), resolutions, index=index, search=search)

    attempt = stage.run(_offer(company="Accenture France", title="AI Architect"))

    assert calls == [("index", "Accenture"), ("search", "AI Architect")]
    assert attempt is not None
    assert attempt.postings_seen == 2
    assert [c.url for c in attempt.candidates] == [search_posting.url]


def test_a_workday_search_goes_through_the_run(sink: RecordingSink) -> None:
    body = (
        b'{"total": 1, "jobPostings": [{"title": "AI Architect", '
        b'"externalPath": "/job/Paris/AI-Architect_R1", "locationsText": "Paris"}]}'
    )
    script = FakeRun(search_answer=lambda call: ok("https://x", body))
    resolutions = MemoryResolutions()
    stage = _stage(FakeFetcher(script), resolutions, EmployerRegistry((ACCENTURE,)))

    attempt = stage.run(_offer(company="Accenture", title="AI Architect"))

    assert [call[3] for call in script.searches] == ["AI Architect", "AI Architect"]
    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert attempt.cause == "http_error"  # the sitemaps were 404s, the search found it


# ---------------------------------------------------------------------------- worker


class Resolver:
    """Records the Offers resolved, or raises ``error``."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.seen: list[UUID] = []
        self.done = threading.Event()

    def __call__(self, offer: Offer) -> ResolutionAttempt | None:
        self.seen.append(offer.id)
        self.done.set()
        if self.error is not None:
            raise self.error
        return None


def test_an_offer_at_the_threshold_is_queued() -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)
    offer = _offer()

    assert worker.enqueue_if_eligible(offer, _score(offer, THRESHOLD))
    assert worker.pending() == 1


def test_a_driven_offer_is_never_queued() -> None:
    # Story 9.3: its posting is chosen, by the user or automatically; nothing is left to find.
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)
    offer = _offer().model_copy(update={"hydration": "driven", "description": "The text."})

    assert not worker.enqueue_if_eligible(offer, _score(offer, THRESHOLD))
    assert worker.pending() == 0


def test_below_the_threshold_nothing_is_queued() -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)
    offer = _offer().model_copy(update={"is_dream": True})  # the dream flag plays no part

    assert not worker.enqueue_if_eligible(offer, _score(offer, THRESHOLD - 1))
    assert worker.pending() == 0


@pytest.mark.parametrize(
    "result",
    [
        "low",
        "skipped",
        "failed",
    ],
)
def test_a_thin_offer_of_a_registry_employer_is_queued_whatever_its_score(result: str) -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)
    offer = _offer(snippet=THIN_SNIPPET)
    outcomes: dict[str, ScoreResult[OfferScore] | StageResult[OfferScore]] = {
        "low": _score(offer, 25),  # a guess on a title, stored before quick fix QF-2
        "skipped": ScoreResult(status="skipped", reason="insufficient_text"),
        "failed": StageResult(status="failed", reason="x"),
    }

    assert worker.enqueue_if_eligible(offer, outcomes[result])
    assert worker.pending() == 1


def test_a_thin_offer_outside_the_registry_is_not_queued() -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)
    offer = _offer(company="Databricks", snippet=THIN_SNIPPET)

    assert not worker.enqueue_if_eligible(
        offer, ScoreResult(status="skipped", reason="insufficient_text")
    )


def test_a_company_outside_the_registry_is_not_queued() -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)
    offer = _offer(company="Databricks")

    assert not worker.enqueue_if_eligible(offer, _score(offer, 95))


def test_a_result_without_a_score_is_not_queued() -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD)

    assert not worker.enqueue_if_eligible(_offer(), StageResult(status="failed", reason="x"))


def test_an_offer_already_waiting_is_not_queued_twice() -> None:
    resolver = Resolver()
    worker = ResolutionWorker(resolver, REGISTRY, threshold=THRESHOLD)
    offer = _offer()

    assert worker.enqueue_if_eligible(offer, _score(offer, 90))
    assert not worker.enqueue_if_eligible(offer, _score(offer, 90))
    assert worker.run_pending() == 1
    assert worker.enqueue_if_eligible(offer, _score(offer, 90))  # no longer waiting


def test_a_worker_error_is_emitted_and_the_worker_goes_on(sink: RecordingSink) -> None:
    resolver = Resolver(RuntimeError("boom with Architecte IA"))
    worker = ResolutionWorker(resolver, REGISTRY, threshold=THRESHOLD)
    first = _offer()
    second = _offer(offer_id=UUID("01920000-0000-7000-8000-0000000000bb"))
    worker.enqueue_if_eligible(first, _score(first, 90))
    worker.enqueue_if_eligible(second, _score(second, 90))

    assert worker.run_pending() == 2

    assert resolver.seen == [first.id, second.id]
    failures = sink.by_event(FAILED_EVENT)
    assert [entry.offer_id for entry in failures] == [first.id, second.id]
    assert "Architecte" not in sink.dumps()


def test_the_thread_drains_the_queue_and_stops() -> None:
    resolver = Resolver()
    worker = ResolutionWorker(resolver, REGISTRY, threshold=THRESHOLD, queue_poll_s=0.01)
    worker.start()
    try:
        offer = _offer()
        worker.enqueue_if_eligible(offer, _score(offer, 90))
        assert resolver.done.wait(5)
    finally:
        worker.stop()
    worker.stop()  # a second stop is a no-op

    assert resolver.seen == [offer.id]


# ---------------------------------------------------------------------------- the hook


def _scored(value: int) -> tuple[MemoryOffers, ScoringWorker, list[UUID], Offer]:
    offers = MemoryOffers()
    offers.offers.append(_offer())
    handed: list[UUID] = []

    def score(offer: Offer) -> StageResult[OfferScore]:
        return _score(offer, value)

    def on_scored(offer: Offer, result: StageResult[OfferScore]) -> None:
        handed.append(offer.id)

    worker = ScoringWorker(score, offers, MemoryScores(), on_scored=on_scored)
    return offers, worker, handed, offers.offers[0]


def test_the_scorer_hands_an_ok_result_over() -> None:
    _, worker, handed, offer = _scored(90)
    worker.enqueue(offer)

    worker.run_pending()

    assert handed == [offer.id]


def test_a_failed_score_is_not_handed_over() -> None:
    offers = MemoryOffers()
    offers.offers.append(_offer())
    handed: list[UUID] = []
    worker = ScoringWorker(
        lambda offer: StageResult(status="failed", reason="x"),
        offers,
        MemoryScores(),
        on_scored=lambda offer, result: handed.append(offer.id),
    )
    worker.enqueue(offers.offers[0])

    worker.run_pending()

    assert handed == []


def test_a_failing_hook_never_affects_scoring(sink: RecordingSink) -> None:
    offers = MemoryOffers()
    offer = _offer()
    offers.offers.append(offer)

    def on_scored(offer: Offer, result: StageResult[OfferScore]) -> None:
        raise RuntimeError("hook broke")

    worker = ScoringWorker(lambda o: _score(o, 90), offers, MemoryScores(), on_scored=on_scored)
    worker.enqueue(offer)

    assert worker.run_pending() == 1

    [entry] = sink.by_event(HOOK_FAILED_EVENT)
    assert entry.offer_id == offer.id
    assert sink.by_event("offer.score_worker_failed") == []
    assert worker.parked() == {}


# ---------------------------------------------------------------------------- review fixes


def test_an_unreachable_attempt_never_short_circuits_a_later_run(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(FakeRun()), MemoryResolutions()  # every read is a 404
    stage = _stage(fetcher, resolutions)
    first = stage.run(_offer())
    fetcher.script = thales_run()  # the employer is back

    second = stage.run(_offer())
    third = stage.run(_offer())

    assert first is not None
    assert second is not None
    assert first.status is ResolutionStatus.EMPLOYER_UNREACHABLE
    assert second.status is ResolutionStatus.CANDIDATES_FOUND
    assert second.run_key != first.run_key
    assert third is None  # a found attempt does short-circuit
    assert fetcher.keys == [first.run_key, second.run_key]


def test_a_second_start_spawns_no_second_drainer() -> None:
    worker = ResolutionWorker(Resolver(), REGISTRY, threshold=THRESHOLD, queue_poll_s=0.01)
    worker.start()
    try:
        before = {t.ident for t in threading.enumerate() if t.name == "propulse-resolver"}
        worker.start()
        after = {t.ident for t in threading.enumerate() if t.name == "propulse-resolver"}
    finally:
        worker.stop()

    assert len(before) == 1
    assert after == before


# ---------------------------------------------------------------------------- review fixes, 2

STORED_AT = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)  # MemoryResolutions' created_at


def test_a_young_unreachable_attempt_is_not_retried_by_the_hook(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(FakeRun()), MemoryResolutions()  # every read is a 404
    clock = {"now": STORED_AT}
    stage = _stage(fetcher, resolutions, now=lambda: clock["now"])
    worker = ResolutionWorker(stage.run, REGISTRY, threshold=THRESHOLD)
    offer = _offer()
    worker.enqueue_if_eligible(offer, _score(offer, 90))
    worker.run_pending()
    fetcher.script = thales_run()

    clock["now"] = STORED_AT + timedelta(hours=5, minutes=59)
    assert worker.enqueue_if_eligible(offer, _score(offer, 90))  # the Scorer hands it over
    worker.run_pending()
    assert len(fetcher.keys) == 1  # no fetch, no row
    assert len(resolutions.attempts) == 1

    clock["now"] = STORED_AT + timedelta(hours=6, minutes=1)
    worker.enqueue_if_eligible(offer, _score(offer, 90))
    worker.run_pending()
    assert len(fetcher.keys) == 2
    assert resolutions.attempts[-1].status is ResolutionStatus.CANDIDATES_FOUND


def test_an_edited_registry_entry_resolves_again(sink: RecordingSink) -> None:
    fetcher, resolutions = FakeFetcher(thales_run()), MemoryResolutions()
    _stage(fetcher, resolutions).run(_offer())
    edited = replace(THALES, aliases=(*THALES.aliases, "Thales SIX"))

    again = _stage(fetcher, resolutions, EmployerRegistry((edited,))).run(_offer())

    assert again is not None
    assert len(fetcher.keys) == 2
    assert resolution_run_key(_offer(), entry_hash(edited)) != resolution_run_key(
        _offer(), entry_hash(THALES)
    )


def test_an_offer_whose_resolve_always_raises_is_parked_after_three(
    sink: RecordingSink,
) -> None:
    resolver = Resolver(RuntimeError("boom"))
    worker = ResolutionWorker(resolver, REGISTRY, threshold=THRESHOLD)
    offer = _offer()

    for _ in range(MAX_FAILURES):
        assert worker.enqueue_if_eligible(offer, _score(offer, 90))
        worker.run_pending()

    assert not worker.enqueue_if_eligible(offer, _score(offer, 90))
    assert len(resolver.seen) == MAX_FAILURES
    [parked] = sink.by_event(PARKED_EVENT)
    assert parked.offer_id == offer.id


def test_a_success_clears_the_failure_count(sink: RecordingSink) -> None:
    resolver = Resolver(RuntimeError("boom"))
    worker = ResolutionWorker(resolver, REGISTRY, threshold=THRESHOLD)
    offer = _offer()
    for _ in range(MAX_FAILURES - 1):
        worker.enqueue_if_eligible(offer, _score(offer, 90))
        worker.run_pending()
    resolver.error = None
    worker.enqueue_if_eligible(offer, _score(offer, 90))
    worker.run_pending()
    resolver.error = RuntimeError("boom")

    for _ in range(MAX_FAILURES - 1):
        assert worker.enqueue_if_eligible(offer, _score(offer, 90))
        worker.run_pending()

    assert worker.enqueue_if_eligible(offer, _score(offer, 90))
    assert sink.by_event(PARKED_EVENT) == []


class DueOffers:
    """An Offer store whose ``get`` raises for one id, and a repository naming two as due."""

    def __init__(self, broken: UUID, good: Offer) -> None:
        self.broken = broken
        self.good = good

    def get(self, offer_id: UUID) -> Offer | None:
        if offer_id == self.broken:
            raise RuntimeError("unreadable row")
        return self.good

    def due(
        self,
        threshold: int,
        retry_before: str,
        declared: Callable[[str], bool] | None = None,
    ) -> list[UUID]:
        return [self.broken, self.good.id]


def test_one_unreadable_offer_does_not_end_the_sweep(sink: RecordingSink) -> None:
    good = _offer(offer_id=UUID("01920000-0000-7000-8000-0000000000cc"))
    broken = UUID("01920000-0000-7000-8000-0000000000dd")
    store = DueOffers(broken, good)
    worker = ResolutionWorker(
        Resolver(),
        REGISTRY,
        threshold=THRESHOLD,
        offers=store,  # type: ignore[arg-type]
        resolutions=store,  # type: ignore[arg-type]
    )

    assert worker.enqueue_due() == 1

    [failure] = sink.by_event(SWEEP_FAILED_EVENT)
    assert failure.offer_id == broken
