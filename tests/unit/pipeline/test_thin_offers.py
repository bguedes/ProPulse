"""A thin Offer through the background Scorer (quick fix QF-2), on the real Scorer stage.

A LinkedIn digest card (title, company, location, nothing else) is skipped without a model
call, is neither counted nor parked, is never queued again by a sweep, is handed to the
resolution worker, and gets a real Score once hydrated.
"""

from collections.abc import Iterator

import pytest

from propulse import observability
from propulse.domain.offers import LINKEDIN_SOURCE, Offer, RawOffer
from propulse.domain.scorable import INSUFFICIENT_TEXT
from propulse.domain.scoring import OfferScore, ScorerOutput
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_scoring import OfferScoring
from propulse.pipeline.resolution import ResolutionWorker
from propulse.pipeline.results import StageResult
from propulse.pipeline.scoring_worker import PARKED_EVENT, REQUEUED_EVENT, ScoringWorker
from propulse.pipeline.stages.score import SKIPPED_EVENT, ScoreStage
from propulse.ports.errors import LlmUnavailable
from tests.fixtures.cv.fakes import FakeGateway, MemoryInputs, RecordingSink
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.resolution import REGISTRY
from tests.fixtures.scoring import (
    CRITERIA,
    MemoryCriteria,
    MemoryLedger,
    MemoryScores,
    cv_version,
    new_score,
    output,
)

POSTING = "Rejoignez l'équipe IA générative. Concevoir des architectures RAG. " * 3


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Clock:
    """A monotonic clock the test moves forward."""

    def __init__(self) -> None:
        self.seconds = 0.0

    def __call__(self) -> float:
        return self.seconds


class Rig:
    """The real Scorer stage behind the worker, on in-memory stores."""

    def __init__(self, *replies: ScorerOutput | Exception) -> None:
        self.offers = MemoryOffers()
        self.scores = MemoryScores()
        self.gateway = FakeGateway(*replies)
        inputs = MemoryInputs()
        inputs.versions = [cv_version()]
        self.stage = ScoreStage(
            self.gateway,
            criteria=MemoryCriteria(CRITERIA),
            inputs=inputs,
            scores=self.scores,
            ledger=MemoryLedger(),
            call_budget_s=60.0,
            chain_version="c" * 16,
        )
        self.handed: list[tuple[Offer, StageResult[OfferScore]]] = []
        self.clock = Clock()
        self.worker = ScoringWorker(
            self.stage.run,
            self.offers,
            self.scores,
            clock=self.clock,
            on_scored=lambda offer, result: self.handed.append((offer, result)),
        )

    def digest_card(self, number: int = 1, company: str = "Thales") -> Offer:
        """Store a digest card, as the watcher does, and keep the Score store's view in step."""
        fields = (f"Architecte IA {number}", company, "Paris")
        added = self.offers.add(
            RawOffer(
                source=LINKEDIN_SOURCE,
                native_id=str(4000 + number),
                title=fields[0],
                company=fields[1],
                location=fields[2],
                listing_url=f"https://www.linkedin.com/jobs/view/{4000 + number}",
                snippet=" · ".join(fields),
            ),
            hydration="snippet_only",
            description=None,
        ).offer
        self.sync()
        return added

    def scoring(self) -> OfferScoring:
        return OfferScoring(
            self.offers, self.scores, MemoryCriteria(CRITERIA), self.stage.run, threshold=50
        )

    def sync(self) -> None:
        self.scores.offers = list(self.offers.offers)

    def sweep_due(self) -> int:
        self.clock.seconds += 10_000.0
        return self.worker.sweep()


def test_a_digest_card_is_skipped_once_and_never_requeued(sink: RecordingSink) -> None:
    rig = Rig()
    card = rig.digest_card()
    rig.worker.enqueue(card)

    assert rig.worker.run_pending() == 1

    assert rig.gateway.calls == []
    assert rig.scores.rows == []
    [entry] = sink.by_event(SKIPPED_EVENT)
    assert entry.offer_id == card.id and entry.payload is not None
    assert entry.payload["reason"] == INSUFFICIENT_TEXT
    assert rig.worker.parked() == {}
    assert sink.by_event(PARKED_EVENT) == []
    # no requeue loop: neither a periodic sweep nor a start puts it back on the queue
    assert rig.sweep_due() == 0
    rig.worker.enqueue_stale()
    assert rig.worker.pending() == 0
    assert sink.by_event(REQUEUED_EVENT) == []
    assert len(sink.by_event(SKIPPED_EVENT)) == 1


def test_a_thin_offer_scored_before_the_fix_is_not_requeued_when_criteria_change(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    card = rig.digest_card()
    rig.scores.add(new_score(card.id, score=25))  # a guess on a title, from before QF-2
    rig.scores.criteria_version = 2  # its Score is now stale

    rig.worker.enqueue_stale()

    assert rig.worker.pending() == 0
    assert rig.gateway.calls == []


def test_the_skip_is_handed_to_resolution_which_queues_a_registry_employer(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    resolver = ResolutionWorker(lambda offer: None, REGISTRY, threshold=70)
    rig.worker = ScoringWorker(
        rig.stage.run, rig.offers, rig.scores, on_scored=resolver.enqueue_if_eligible
    )
    declared = rig.digest_card(1, company="Thales")
    undeclared = rig.digest_card(2, company="Databricks")
    rig.worker.enqueue(declared)
    rig.worker.enqueue(undeclared)

    assert rig.worker.run_pending() == 2

    assert rig.gateway.calls == []
    assert resolver.pending() == 1  # Thales is declared; Databricks is not, and is not read


def test_a_hydrated_thin_offer_gets_a_real_score(sink: RecordingSink) -> None:
    rig = Rig(output(score=86))
    card = rig.digest_card()
    service = ManualOfferService(rig.offers, on_hydrated=rig.worker.enqueue)
    rig.worker.enqueue(card)
    rig.worker.run_pending()
    assert rig.handed[-1][1].status == "skipped"

    service.hydrate(card.id, text=POSTING, apply_url=None)
    rig.sync()

    assert rig.worker.run_pending() == 1
    assert len(rig.gateway.calls) == 1
    offer, result = rig.handed[-1]
    assert offer.id == card.id and offer.description == POSTING
    assert result.status == "ok"
    assert result.artifact is not None and result.artifact.score == 86
    assert [row.offer_id for row in rig.scores.rows] == [card.id]


def test_a_failed_re_score_after_hydration_hides_the_guess_and_the_sweep_retries(
    sink: RecordingSink,
) -> None:
    rig = Rig(LlmUnavailable("the SCORER model is down"), output(score=88))
    card = rig.digest_card()
    rig.scores.add(new_score(card.id, score=25))  # the pre-QF-2 guess on the title
    service = ManualOfferService(rig.offers, on_hydrated=rig.worker.enqueue)

    service.hydrate(card.id, text=POSTING, apply_url=None)
    rig.sync()
    assert rig.worker.run_pending() == 1  # the re-score fails: no new Score

    hydrated = rig.offers.get(card.id)
    assert hydrated is not None
    assert rig.scoring().describe(hydrated).score is None  # the 25 never shows
    assert card.id in rig.scores.stale_or_unscored()
    assert rig.sweep_due() == 1
    assert rig.worker.run_pending() == 1
    assert rig.scoring().describe(hydrated).score == 88
    assert rig.sweep_due() == 0


def test_a_lost_enqueue_after_hydration_is_caught_by_the_sweep(sink: RecordingSink) -> None:
    rig = Rig(output(score=79))
    card = rig.digest_card()
    rig.scores.add(new_score(card.id, score=25))
    ManualOfferService(rig.offers).hydrate(card.id, text=POSTING, apply_url=None)  # no hand-over
    rig.sync()

    assert rig.sweep_due() == 1
    assert rig.worker.run_pending() == 1
    assert len(rig.gateway.calls) == 1
    hydrated = rig.offers.get(card.id)
    assert hydrated is not None and rig.scoring().describe(hydrated).score == 79
