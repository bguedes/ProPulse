"""Stories 8.3b and 8.4a's acceptance: a scored digest offer finds its posting, and reads it.

The real Scorer worker hands its ``ok`` result to the real resolution worker, whose stage reads
the employer's sitemap through a scripted careers run and appends to the real store; then
(8.4a) it reads the top candidate's page in the same run and appends the posting read, the
Offer itself untouched.
"""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, text

from propulse.adapters.careers import index_employer, read_posting, search_workday
from propulse.adapters.store import (
    StoreOffers,
    StorePostingReads,
    StoreResolutions,
    StoreScores,
    StoreSessions,
    run_migrations,
)
from propulse.domain.offers import Offer, RawOffer
from propulse.domain.resolution import ResolutionStatus
from propulse.domain.scoring import OfferScore
from propulse.pipeline.resolution import ResolutionWorker, ResolveStage
from propulse.pipeline.results import StageResult
from propulse.pipeline.scoring_worker import ScoringWorker
from tests.fixtures.resolution import (
    REGISTRY,
    THALES_APPLY,
    THALES_DESCRIPTION,
    THALES_POSTING,
    FakeFetcher,
    thales_run,
)
from tests.fixtures.scoring import MemoryScores, new_score
from tests.unit.adapters.careers.readers import FakeRun, failed

THRESHOLD = 70


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608 - fixed names


def test_a_scored_thales_offer_gets_one_attempt_and_its_candidate(
    make_engine: Callable[..., Engine],
) -> None:
    engine = make_engine()
    run_migrations(engine)
    sessions = StoreSessions(engine)
    offers, resolutions = StoreOffers(sessions), StoreResolutions(sessions)
    raw = RawOffer(
        source="linkedin",
        native_id="4242",
        title="Architecte IA H/F",
        company="Thales",
        location="Paris",
        listing_url="https://www.linkedin.com/jobs/view/4242",
        snippet="snippet",
    )
    offer = offers.add(raw, hydration="snippet_only", description=None).offer
    fetcher = FakeFetcher(thales_run())
    stage = ResolveStage(
        REGISTRY, fetcher, resolutions, index=index_employer, search=search_workday
    )
    resolver = ResolutionWorker(stage.run, REGISTRY, threshold=THRESHOLD)
    scores = MemoryScores()

    def score(scored: Offer) -> StageResult[OfferScore]:
        return StageResult(status="ok", artifact=scores.add(new_score(scored.id, score=85)))

    scorer = ScoringWorker(score, offers, scores, on_scored=resolver.enqueue_if_eligible)
    scorer.enqueue(offer)

    assert scorer.run_pending() == 1
    assert resolver.run_pending() == 1
    scorer.enqueue(offer)  # scored again: the same inputs fetch and write nothing
    scorer.run_pending()
    resolver.run_pending()

    assert (_count(engine, "resolution_attempts"), _count(engine, "resolution_candidates")) == (
        1,
        1,
    )
    attempt = resolutions.latest_for_offer(offer.id)
    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert [(c.title, c.location, c.url, c.similarity) for c in attempt.candidates] == [
        ("Architecte IA", None, THALES_POSTING, 1000)
    ]
    assert len(fetcher.keys) == 1
    stored = offers.get(offer.id)
    assert stored is not None
    assert stored.hydration == "snippet_only"
    assert stored.description is None
    assert stored.apply_url is None


# ---------------------------------------------------------------------------- the sweep (loop 1)

AT = datetime(2026, 10, 2, 6, 0, tzinfo=UTC)


class Rig:
    """A real store, an offer of the registry employer, and a worker factory on it."""

    def __init__(self, engine: Engine, score: int = 85) -> None:
        run_migrations(engine)
        sessions = StoreSessions(engine)
        self.engine = engine
        self.offers = StoreOffers(sessions)
        self.resolutions = StoreResolutions(sessions, clock=lambda: AT)
        self.postings = StorePostingReads(sessions, clock=lambda: AT)
        self.scores = StoreScores(sessions)
        raw = RawOffer(
            source="linkedin",
            native_id="4242",
            title="Architecte IA H/F",
            company="Thales",
            location="Paris",
            listing_url="https://www.linkedin.com/jobs/view/4242",
            snippet="snippet",
        )
        self.offer = self.offers.add(raw, hydration="snippet_only", description=None).offer
        self.scores.add(new_score(self.offer.id, score=score))
        self.fetcher = FakeFetcher(thales_run())

    def worker(self, now: datetime = AT) -> ResolutionWorker:
        stage = ResolveStage(
            REGISTRY,
            self.fetcher,
            self.resolutions,
            index=index_employer,
            search=search_workday,
            postings=self.postings,
            read=read_posting,
            now=lambda: now,
        )
        return ResolutionWorker(
            stage.run,
            REGISTRY,
            threshold=THRESHOLD,
            offers=self.offers,
            resolutions=self.resolutions,
            queue_poll_s=0.01,
            now=lambda: now,
        )


def test_an_offer_scored_before_the_resolver_existed_is_resolved_at_start(
    make_engine: Callable[..., Engine],
) -> None:
    rig = Rig(make_engine())  # scored already: no scoring event will ever hand it over
    worker = rig.worker()

    assert worker.enqueue_due() == 1
    assert worker.run_pending() == 1

    attempt = rig.resolutions.latest_for_offer(rig.offer.id)
    assert attempt is not None
    assert attempt.status is ResolutionStatus.CANDIDATES_FOUND
    assert worker.enqueue_due() == 0  # resolved: no longer due


def test_a_low_score_is_never_due(make_engine: Callable[..., Engine]) -> None:
    rig = Rig(make_engine(), score=THRESHOLD - 1)

    assert rig.worker().enqueue_due() == 0
    assert rig.fetcher.keys == []


def test_an_unreachable_attempt_is_retried_after_six_hours_and_not_before(
    make_engine: Callable[..., Engine],
) -> None:
    rig = Rig(make_engine())
    rig.fetcher.script = FakeRun()  # every read is a 404
    first = rig.worker()
    first.enqueue_due()
    first.run_pending()
    rig.fetcher.script = thales_run()

    assert rig.worker(AT + timedelta(hours=5, minutes=59)).enqueue_due() == 0
    later = rig.worker(AT + timedelta(hours=6, minutes=1))
    assert later.enqueue_due() == 1
    later.run_pending()

    assert _count(rig.engine, "resolution_attempts") == 2
    latest = rig.resolutions.latest_for_offer(rig.offer.id)
    assert latest is not None
    assert latest.status is ResolutionStatus.CANDIDATES_FOUND


def test_an_offer_queued_at_stop_is_resolved_at_the_next_start(
    make_engine: Callable[..., Engine],
) -> None:
    rig = Rig(make_engine())
    before = rig.worker()
    assert before.enqueue_due() == 1  # queued, then the app stops before it drains
    before.stop()

    after = rig.worker()
    after.start()
    try:
        for _ in range(500):
            if rig.resolutions.latest_for_offer(rig.offer.id) is not None:
                break
            threading.Event().wait(0.01)
    finally:
        after.stop()

    assert rig.resolutions.latest_for_offer(rig.offer.id) is not None
    assert _count(rig.engine, "resolution_attempts") == 1


# ---------------------------------------------------------------------------- the read (8.4a)


def _reads(engine: Engine) -> list[tuple[str, str | None, str | None]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT status, description, apply_url FROM posting_reads ORDER BY id")
        )
        return [(row.status, row.description, row.apply_url) for row in rows]


def test_a_thales_offer_drained_by_the_worker_gets_one_ok_read_and_stays_untouched(
    make_engine: Callable[..., Engine],
) -> None:
    rig = Rig(make_engine())
    worker = rig.worker()
    before = rig.offers.get(rig.offer.id)

    assert worker.enqueue_due() == 1
    assert worker.run_pending() == 1
    assert worker.enqueue_due() == 0  # resolved and read: no longer due

    assert _reads(rig.engine) == [("ok", THALES_DESCRIPTION, THALES_APPLY)]
    attempt = rig.resolutions.latest_for_offer(rig.offer.id)
    assert attempt is not None
    read = rig.postings.latest_ok_for(rig.offer.id, attempt.run_key, 1)
    assert read is not None
    assert read.read.url == THALES_POSTING
    after = rig.offers.get(rig.offer.id)
    assert after == before
    assert after is not None
    assert (after.hydration, after.description, after.apply_url) == ("snippet_only", None, None)
    assert len(rig.fetcher.keys) == 1  # the index and the read shared one careers run


def test_an_offer_resolved_before_the_read_existed_is_read_by_the_sweep(
    make_engine: Callable[..., Engine],
) -> None:
    rig = Rig(make_engine())
    unread = ResolveStage(
        REGISTRY, rig.fetcher, rig.resolutions, index=index_employer, search=search_workday
    )
    unread.run(rig.offer)  # story 8.3b's stage: candidates, no read
    assert _reads(rig.engine) == []

    worker = rig.worker()
    assert worker.enqueue_due() == 1
    worker.run_pending()

    assert _count(rig.engine, "resolution_attempts") == 1
    assert _reads(rig.engine) == [("ok", THALES_DESCRIPTION, THALES_APPLY)]
    assert worker.enqueue_due() == 0


def test_an_unreachable_read_is_swept_again_after_six_hours(
    make_engine: Callable[..., Engine],
) -> None:
    rig = Rig(make_engine())
    rig.fetcher.script.pages[THALES_POSTING] = failed(THALES_POSTING)
    first = rig.worker()
    first.enqueue_due()
    first.run_pending()
    assert [status for status, _, _ in _reads(rig.engine)] == ["unreachable"]
    rig.fetcher.script = thales_run()

    assert rig.worker(AT + timedelta(hours=5, minutes=59)).enqueue_due() == 0
    later = rig.worker(AT + timedelta(hours=6, minutes=1))
    assert later.enqueue_due() == 1
    later.run_pending()

    assert [status for status, _, _ in _reads(rig.engine)] == ["unreachable", "ok"]
    assert _count(rig.engine, "resolution_attempts") == 1
