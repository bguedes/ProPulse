"""The adaptation and generation routes on the real services and stage, over in-memory stores.

The generation worker is not started: :meth:`Rig.drain` runs the queued jobs in the test's
thread, and :meth:`Rig.cli` is a client whose every pause between two reads of a job drains.
"""

from datetime import datetime

from fastapi.testclient import TestClient

from propulse.api.app import create_app
from propulse.api.offer_client import OfferClient
from propulse.api.package import page_url
from propulse.domain.llm import LlmRole
from propulse.domain.offers import MANUAL_SOURCE, RawOffer
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition
from propulse.pipeline.answer_book import AnswerBook
from propulse.pipeline.brief import BriefReader
from propulse.pipeline.field_lists import FieldLists
from propulse.pipeline.field_reading import FieldReading
from propulse.pipeline.form_driving import FormDriving
from propulse.pipeline.generation import (
    GenerationService,
    GenerationWorker,
    JobRunner,
    adapt_stage,
    answers_stage,
)
from propulse.pipeline.manual_offer import ManualOfferService
from propulse.pipeline.offer_package import OfferPackage
from propulse.pipeline.prefill import Prefill, PrefillStates
from propulse.pipeline.prefill_flow import LockedReading, PrefillFlow
from propulse.pipeline.stages.adapt import AdaptStage
from propulse.pipeline.submission import Submission
from tests.fixtures.adaptation import (
    FakeExporter,
    MemoryAdaptations,
    MemoryRejections,
    RoleGateway,
    RoleReply,
    faithful_extractor,
    score_in,
)
from tests.fixtures.answers import (
    TICKS,
    MemoryAnswerDrafts,
    MemoryAnswerEdits,
    MemoryApplications,
    build_answers_stage,
    drafter,
)
from tests.fixtures.applications import MemoryApplicationTransitions
from tests.fixtures.brief import MemoryProducers
from tests.fixtures.cv.fakes import MemoryInputs
from tests.fixtures.jobs import MemoryJobs
from tests.fixtures.observed import MemoryObservedForms, RecordingDriver
from tests.fixtures.offers import MemoryOffers
from tests.fixtures.packages import MemoryPackageSnapshots
from tests.fixtures.prefills import MemoryPrefills
from tests.fixtures.scoring import MemoryLedger, MemoryScores, cv_version

GREEN = GateReport(
    results=tuple(
        CheckResult(precondition=item, outcome=CheckOutcome.PASS, resolved="ok")
        for item in Precondition
    )
)
RED = GateReport(
    results=(
        CheckResult(
            precondition=Precondition.KEYCHAIN,
            outcome=CheckOutcome.FAIL,
            resolved="x",
            remedy="fix it",
        ),
    )
)
CLI = {"X-ProPulse-Client": "cli"}
PAGE_URL = "http://127.0.0.1:8000/offers/1/package"


def tick() -> datetime:
    """The shared fixture clock (:data:`~tests.fixtures.answers.TICKS`), as a time: the reads,
    the drafts, the pre-fills and the step's "now" all agree on one timeline (story 9.5)."""
    return datetime.fromisoformat(TICKS())


class AdapterGateway(RoleGateway):
    """A gateway whose extractor pairs faithfully; ``script`` scripts the adapter."""

    def __init__(self) -> None:
        super().__init__(
            {
                LlmRole.CV_ADAPTER: [],
                LlmRole.CLAIM_EXTRACTOR: [faithful_extractor],
                LlmRole.ANSWER_DRAFTER: [drafter()],
            }
        )

    def script(self, *replies: RoleReply) -> None:  # type: ignore[override]
        super().script(LlmRole.CV_ADAPTER, *replies)


class Rig:
    """The routes on the real service and stage, over in-memory stores and a fake exporter."""

    def __init__(self, *, gate: GateReport = GREEN) -> None:
        self.gateway = AdapterGateway()
        self.offers = MemoryOffers()
        self.scores = MemoryScores()
        self.inputs = MemoryInputs()
        self.inputs.versions = [cv_version()]
        self.adaptations = MemoryAdaptations()
        self.rejections = MemoryRejections()
        self.exporter = FakeExporter()
        stage = AdaptStage(
            self.gateway,
            inputs=self.inputs,
            scores=self.scores,
            adaptations=self.adaptations,
            rejections=self.rejections,
            ledger=MemoryLedger(),
            call_budget_s=900.0,
            chain_version="f" * 16,
            extractor_budget_s=300.0,
            extractor_chain_version="a" * 16,
            page_url=page_url,
        )
        manual = ManualOfferService(self.offers)
        self.observed = MemoryObservedForms()
        self.field_lists = lists = FieldLists(self.observed)
        self.driver = RecordingDriver()
        self.reader = FieldReading(FormDriving(self.driver), self.observed, lists, clock=tick)
        self.drafts = MemoryAnswerDrafts()
        self.edits = MemoryAnswerEdits()
        self.applications = MemoryApplications(self.offers.applications)
        self.answers = AnswerBook(
            manual.get, self.applications, self.drafts, self.edits, self.scores, field_lists=lists
        )
        self.snapshots = MemoryPackageSnapshots()
        self.transitions = MemoryApplicationTransitions(self.offers.applications, self.snapshots)
        self.submission = Submission(manual.get, self.applications, self.transitions)
        self.jobs = MemoryJobs()
        self.drafting = drafting = build_answers_stage(
            self.gateway,
            self.adaptations,
            stage.cache_key,
            self.drafts,
            inputs=self.inputs,
            field_lists=lists,
        )
        self.service = OfferPackage(
            manual.get,
            stage.run,
            self.adaptations,
            self.exporter,
            cache_key=stage.cache_key,
            rejections=self.rejections,
            applications=self.applications,
            answers=self.answers.read,
            snapshots=self.snapshots,
            latest_job=self.jobs.latest_for_offer,
            answers_cache_key=drafting.cache_key,
            field_lists=lists,
        )
        stages = {"adapt": adapt_stage(stage.run), "answers": answers_stage(drafting.run)}
        self.worker = GenerationWorker(
            JobRunner(  # type: ignore[arg-type]
                self.jobs,
                manual.get,
                stages,
                answers_only=answers_stage(drafting.run_answers),
            ),
            self.jobs,
        )
        self.generation = GenerationService(
            manual.get,
            stage.cache_key,
            self.jobs,
            self.worker,
            answers_ready=drafting.cache_key,
        )
        self.producers = MemoryProducers()
        self.prefills = MemoryPrefills()
        self.prefill_states = PrefillStates(
            self.service.current,
            self.jobs.latest_for_offer,
            self.applications.for_offer,
            self.prefills,
            latest_draft=self.drafts.current,
            complete=lambda offer: not self.service.needs_drafting(offer),
            clock=tick,
        )
        self.prefill = Prefill(
            manual.get,
            self.service.package,
            lists,
            self.observed,
            FormDriving(self.driver),
            self.prefills,
            application=self.applications.for_offer,
            file_hashes=lambda snapshot: self.exporter.file_hashes(
                snapshot.offer_id, snapshot.package_version, snapshot.cv_document
            ),
            clock=tick,
        )
        self.flow = PrefillFlow(
            manual.get,
            self.reader,
            self.prefill,
            lists,
            self.prefill_states.state,
            needs_drafting=self.service.needs_drafting,
            start_answers=lambda offer: self.generation.start(offer.id, scope="answers"),
        )
        self.brief = BriefReader(
            manual.get,
            self.scores,
            self.service.current,
            self.answers.read,
            self.jobs.latest_for_offer,
            self.producers,
            fill=lambda offer_id, target: target,
            page_url=page_url,
            latest_package=self.snapshots.latest_for_offer,
            application=self.applications.for_offer,
            submitted=self.transitions.submitted,
            field_lists=lists,
            prefill_state=self.prefill_states.state,
            answers_key=drafting.cache_key,
        )
        app = create_app(
            lambda: gate,
            offers=manual,
            field_lists=lists,
            form_reader=LockedReading(self.flow),
            prefill=self.flow,
            prefill_states=self.prefill_states,
            package=self.service,
            jobs=self.generation,
            latest_jobs=self.generation,
            answers=self.answers,
            brief=self.brief,
            submission=self.submission,
            ttl=0,
        )
        self.client = TestClient(app, headers=CLI)

    def drain(self, seconds: float = 0.0) -> None:
        """Run every queued job now, in this thread; a pause of the CLI's follow loop."""
        self.worker.run_pending()

    def cli(self) -> OfferClient:
        """The CLI's client on this app, whose pauses run the queued jobs."""
        return OfferClient(TestClient(self.client.app, headers=CLI), pause=self.drain)

    def add(
        self,
        title: str = "Architect",
        *,
        hydration: str = "pasted",
        scored: bool = True,
        matched: tuple[str, ...] | None = None,
        apply_url: str | None = None,
    ) -> int:
        number = len(self.offers.offers) + 1
        raw = RawOffer(
            source=MANUAL_SOURCE,
            native_id=f"https://example.com/{number}",
            title=title,
            company="Corp",
            listing_url=f"https://example.com/{number}",
            snippet="text",
        )
        offer = self.offers.add(
            raw,
            hydration=hydration,  # type: ignore[arg-type]
            description="Full text.",
        ).offer
        if apply_url is not None:
            offer = offer.model_copy(update={"apply_url": apply_url})
            self.offers._replace(offer)
        if scored:
            score = score_in(offer, "fr")
            if matched is not None:
                score = score.model_copy(update={"matched": matched})
            self.scores.add(score)
        return offer.display_no
