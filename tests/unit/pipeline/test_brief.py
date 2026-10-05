"""The Application Brief's read (story 3.9A): one read of every part, from the store alone."""

from collections.abc import Iterator
from uuid import UUID

import pytest

from propulse import observability
from propulse.domain.adaptation import Adaptation, NewAdaptation, NewRejection, Rejection
from propulse.domain.answers import AnswerDraft, AnswerView, DraftedAnswer, NewAnswerDraft
from propulse.domain.applications import ApplicationAction, ApplicationStatus
from propulse.domain.ats import AtsTarget
from propulse.domain.brief import ModelMarker
from propulse.domain.ensemble_adoption import EnsembleFallback
from propulse.domain.ids import uuid7
from propulse.domain.jobs import Job, JobResult, JobStatus, JobSummary
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.pipeline.answer_book import AnswerBook, offer_questions
from propulse.pipeline.brief import PART_FAILED_EVENT, BriefReader
from propulse.pipeline.field_lists import ResolvedList
from propulse.pipeline.offer_package import OfferPackage
from propulse.pipeline.stages.adapt import AdaptStage
from propulse.ports.errors import OfferNotFound, StoreError, StoreUnavailable
from tests.fixtures.adaptation import (
    ADAPTED_MARKER,
    FakeExporter,
    MemoryAdaptations,
    MemoryRejections,
    RoleGateway,
    adapted_document,
    faithful_extractor,
    score_in,
)
from tests.fixtures.answers import (
    ANSWER_MARKER,
    EN_TEXT,
    MemoryAnswerDrafts,
    MemoryAnswerEdits,
    MemoryApplications,
    application_of,
)
from tests.fixtures.applications import MemoryApplicationTransitions
from tests.fixtures.brief import MemoryProducers
from tests.fixtures.cv.fakes import MemoryInputs, RecordingSink
from tests.fixtures.packages import MemoryPackageSnapshots
from tests.fixtures.scoring import MemoryLedger, MemoryScores, cv_version, offer

GREENHOUSE = "https://boards.greenhouse.io/example/jobs/1"
PAGE = "http://127.0.0.1:8765/offers/{n}/package"


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


class Rig:
    """The reader on a real adapt stage and answer book, over in-memory stores."""

    def __init__(self, *, apply_url: str | None = GREENHOUSE, hydrated: bool = True) -> None:
        base = offer(description="We build RAG platforms." if hydrated else None)
        self.offer = base.model_copy(
            update={"apply_url": apply_url, "hydration": "pasted" if hydrated else "snippet_only"}
        )
        self.gateway = RoleGateway(
            {
                LlmRole.CV_ADAPTER: [adapted_document() for _ in range(3)],
                LlmRole.CLAIM_EXTRACTOR: [faithful_extractor],
            }
        )
        self.adaptations = MemoryAdaptations()
        self.rejections = MemoryRejections()
        self.scores = MemoryScores()
        self.inputs = MemoryInputs()
        self.inputs.versions = [cv_version()]
        self.stage = AdaptStage(
            self.gateway,
            inputs=self.inputs,
            scores=self.scores,
            adaptations=self.adaptations,
            rejections=self.rejections,
            ledger=MemoryLedger(),
            call_budget_s=900.0,
            chain_version="e" * 16,
            extractor_budget_s=300.0,
            extractor_chain_version="f" * 16,
        )
        self.drafts = MemoryAnswerDrafts()
        self.edits = MemoryAnswerEdits()
        self.applications = MemoryApplications(
            {self.offer.id: application_of(self.offer)} if hydrated else {}
        )
        self.book = AnswerBook(self.find, self.applications, self.drafts, self.edits, self.scores)
        self.snapshots = MemoryPackageSnapshots()
        self.transitions = MemoryApplicationTransitions(
            self.applications.applications, self.snapshots
        )
        self.package = OfferPackage(
            self.find,
            self.stage.run,
            self.adaptations,
            FakeExporter(),
            cache_key=self.stage.cache_key,
            rejections=self.rejections,
            applications=self.applications,
            answers=self.book.read,
            snapshots=self.snapshots,
            latest_job=self.latest_job,
            answers_cache_key=self.answers_key,
        )
        self.job: Job | None = None
        self.job_failure: Exception | None = None
        self.producers = MemoryProducers()
        self.fills: list[UUID] = []
        self.reader = BriefReader(
            self.find,
            self.scores,
            self.package.current,
            self.book.read,
            self.latest_job,
            self.producers,
            fill=self.fill,
            page_url=lambda n: PAGE.format(n=n),
            latest_package=self.snapshots.latest_for_offer,
            application=self.applications.for_offer,
            submitted=self.transitions.submitted,
        )

    def find(self, ref: UUID | int) -> Offer:
        if ref in (self.offer.id, self.offer.display_no):
            return self.offer
        raise OfferNotFound("no Offer has this id or number")

    def answers_key(self, _: Offer, __: object = None) -> str:
        """The latest draft's own key: the Brief's drafts are current by construction."""
        return self.drafts.rows[-1].cache_key if self.drafts.rows else ""

    def latest_job(self, offer_id: UUID) -> Job | None:
        if self.job_failure is not None:
            raise self.job_failure
        return self.job

    def fill(self, offer_id: UUID, target: AtsTarget) -> AtsTarget:
        self.fills.append(offer_id)
        return target

    def score(self) -> str:
        return self.scores.add(score_in(self.offer.id)).run_key

    def adapt(self) -> str:
        _, result = self.package.adapt(self.offer.id)
        assert result.artifact is not None
        return result.artifact.run_key

    def draft(self, *, labels: tuple[str, ...] | None = None) -> AnswerDraft:
        fields = offer_questions(self.offer)
        chosen = labels if labels is not None else tuple(field.label for field in fields)
        budgets = {field.label: field.char_budget for field in fields}
        key = f"{len(self.drafts.rows) + 1:016x}"
        return self.drafts.add(
            NewAnswerDraft(
                run_key=key,
                cache_key=key,
                offer_id=self.offer.id,
                target_language="en",
                prompt_version="p",
                answers=tuple(
                    DraftedAnswer(field=label, text=EN_TEXT, char_budget=budgets.get(label, 2000))
                    for label in chosen
                ),
            )
        )

    def finished(
        self,
        result: JobResult = "ok",
        answers: JobResult | None = "ok",
        status: JobStatus = JobStatus.FINISHED,
    ) -> None:
        self.job = Job(
            id=uuid7(),
            offer_id=self.offer.id,
            display_no=self.offer.display_no,
            status=status,
            result=None if status is not JobStatus.FINISHED else result,
            summary=JobSummary(answers=2, answers_result=answers),
            created_at="2026-09-30T08:00:00.000Z",
        )

    def complete(self) -> tuple[str, str, AnswerDraft]:
        """Score, adapt and draft, each marked in the ledger."""
        score_key = self.score()
        adapt_key = self.adapt()
        draft = self.draft()
        self.producers.rows = {
            (score_key, "SCORER"): ("ollama", "qwen3:14b"),
            (adapt_key, "CV_ADAPTER"): ("anthropic", "claude-sonnet-5"),
            (draft.run_key, "ANSWER_DRAFTER"): ("lmstudio", "gemma-4"),
        }
        return score_key, adapt_key, draft


# --------------------------------------------------------------------------- the matrix


def test_a_complete_package_fills_every_part_and_marks_it(sink: RecordingSink) -> None:
    rig = Rig()
    rig.complete()
    rig.finished()
    before = sink.events()

    view = rig.reader.brief(rig.offer.display_no)

    assert (view.display_no, view.title, view.company) == (1, rig.offer.title, "Example Corp")
    assert (view.hydration, view.apply_url, view.location) == ("pasted", GREENHOUSE, "Paris")
    assert view.score is not None and view.score.score == 80
    assert view.score.band == "mid" and view.score.target_language == "en"
    assert view.score.marker == ModelMarker(provider="ollama", model="qwen3:14b", locality="local")
    assert view.cv is not None
    assert view.cv.marker == ModelMarker(
        provider="anthropic", model="claude-sonnet-5", locality="hosted"
    )
    assert view.cv.cv_document.summary[0].startswith(ADAPTED_MARKER)
    assert view.cv.section_regularity.checks == 7
    assert view.cv.package_url == PAGE.format(n=1)
    assert view.rejection is None
    assert view.answers is not None
    assert [answer.field for answer in view.answers.views] == [
        field.label for field in offer_questions(rig.offer)
    ]
    assert view.answers.marker == ModelMarker(
        provider="lmstudio", model="gemma-4", locality="local"
    )
    assert view.field_list.ats == "greenhouse"
    assert rig.fills == [rig.offer.id]
    assert view.job is not None and view.job.status == "finished"
    assert view.job.summary.answers == 2
    assert view.complete is True
    assert sink.events() == before, "a read records nothing"


def test_a_snippet_only_offer_has_no_cv_no_answers_and_is_not_complete() -> None:
    rig = Rig(hydrated=False)
    rig.score()

    view = rig.reader.brief(rig.offer.id)

    assert view.hydration == "snippet_only"
    assert view.score is not None
    assert (view.cv, view.rejection, view.answers, view.job) == (None, None, None, None)
    assert view.complete is False


def test_a_running_job_shows_the_stored_parts_and_is_not_complete() -> None:
    rig = Rig()
    rig.complete()
    rig.finished(status=JobStatus.RUNNING)

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None and view.answers is not None
    assert view.job is not None and view.job.status == "running" and view.job.result is None
    assert view.complete is False


def test_only_a_rejection_under_the_current_key_shows_the_rejection() -> None:
    rig = Rig()
    rig.score()
    key = rig.stage.cache_key(rig.offer)
    rig.rejections.add(
        NewRejection(
            run_key=key,
            cache_key=key,
            offer_id=rig.offer.id,
            cv_document=adapted_document(),
            target_language="en",
            cv_version=1,
            prompt_version="p",
            detected_language="fr",
        )
    )

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is None
    assert view.rejection is not None
    assert view.rejection.claims_failed is False
    assert view.rejection.detected_language == "fr"
    assert (view.rejection.findings, view.rejection.drops) == (0, 0)
    assert view.rejection.package_url == PAGE.format(n=1)
    assert view.complete is False


def test_an_adaptation_under_an_older_key_only_is_no_cv() -> None:
    rig = Rig()
    rig.complete()
    rig.inputs.versions = [cv_version(), cv_version(2)]

    view = rig.reader.brief(rig.offer.id)

    assert (view.cv, view.rejection) == (None, None)
    assert view.complete is False


def test_an_adaptation_returned_from_the_cache_keeps_its_marker() -> None:
    rig = Rig()
    _, adapt_key, _ = rig.complete()
    _, again = rig.package.adapt(rig.offer.id)
    assert again.cache_hit is True

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None and view.cv.marker is not None
    assert view.cv.marker.model == "claude-sonnet-5"
    assert again.artifact is not None and again.artifact.run_key == adapt_key


def test_an_artifact_without_a_ledger_row_has_no_marker() -> None:
    rig = Rig()
    rig.complete()
    rig.producers.rows = {}

    view = rig.reader.brief(rig.offer.id)

    assert view.score is not None and view.score.marker is None
    assert view.cv is not None and view.cv.marker is None
    assert view.answers is not None and view.answers.marker is None


def test_answers_that_cannot_be_read_are_null_and_recorded(sink: RecordingSink) -> None:
    rig = Rig()
    rig.complete()
    rig.drafts.fail = True

    view = rig.reader.brief(rig.offer.id)

    assert view.answers is None
    assert view.cv is not None
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.payload == {"part": "answers", "error_type": "StoreError"}
    assert ANSWER_MARKER not in sink.dumps() and ADAPTED_MARKER not in sink.dumps()


def test_an_unknown_offer_is_not_found() -> None:
    rig = Rig()

    with pytest.raises(OfferNotFound):
        rig.reader.brief(99)


# --------------------------------------------------------------------------- failures


def test_an_offer_that_cannot_be_read_raises() -> None:
    rig = Rig()

    def broken(ref: UUID | int) -> Offer:
        raise StoreUnavailable("down")

    reader = BriefReader(
        broken,
        rig.scores,
        rig.package.current,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=rig.fill,
        page_url=str,
        latest_package=rig.snapshots.latest_for_offer,
    )

    with pytest.raises(StoreUnavailable):
        reader.brief(1)


def test_a_job_that_cannot_be_read_is_null_and_leaves_the_brief_incomplete(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.complete()
    rig.job_failure = StoreError("down")

    view = rig.reader.brief(rig.offer.id)

    assert view.job is None
    assert view.complete is False
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.payload == {"part": "job", "error_type": "StoreError"}


def test_markers_that_cannot_be_read_are_null_and_recorded(sink: RecordingSink) -> None:
    rig = Rig()
    rig.complete()
    rig.producers.fail = StoreUnavailable("down")

    view = rig.reader.brief(rig.offer.id)

    assert view.score is not None and view.score.marker is None
    assert view.cv is not None and view.cv.marker is None
    assert view.answers is not None and view.answers.marker is None
    parts = [entry.payload["part"] for entry in sink.by_event(PART_FAILED_EVENT)]
    assert parts == ["marker.SCORER", "marker.CV_ADAPTER", "marker.ANSWER_DRAFTER"]


def test_a_score_that_cannot_be_read_is_null_and_recorded(
    sink: RecordingSink, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(hydrated=False)

    def broken(offer_ids: object) -> dict[UUID, object]:
        raise StoreError("down")

    monkeypatch.setattr(rig.scores, "current", broken)

    view = rig.reader.brief(rig.offer.id)

    assert view.score is None
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.payload == {"part": "score", "error_type": "StoreError"}


def test_an_adaptation_that_cannot_be_read_is_null_and_recorded(sink: RecordingSink) -> None:
    rig = Rig()
    rig.score()

    def broken(offer: Offer) -> None:
        raise StoreError("down")

    reader = BriefReader(
        rig.find,
        rig.scores,
        broken,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=rig.fill,
        page_url=str,
        latest_package=rig.snapshots.latest_for_offer,
    )

    view = reader.brief(rig.offer.id)

    assert view.cv is None
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.payload == {"part": "cv", "error_type": "StoreError"}


def test_an_unscored_offer_has_no_score_and_no_cv(sink: RecordingSink) -> None:
    rig = Rig()

    view = rig.reader.brief(rig.offer.id)

    assert (view.score, view.cv, view.rejection) == (None, None, None)
    assert sink.by_event(PART_FAILED_EVENT) == []


# --------------------------------------------------------------------------- completeness


def test_without_a_job_a_current_adaptation_and_draft_are_complete() -> None:
    rig = Rig()
    rig.complete()

    assert rig.reader.brief(rig.offer.id).complete is True


def test_without_a_job_a_stale_draft_is_not_complete() -> None:
    rig = Rig()
    rig.complete()
    rig.draft(labels=("Another question",))

    view = rig.reader.brief(rig.offer.id)

    assert view.answers is not None and all(answer.stale for answer in view.answers.views)
    assert view.complete is False


def test_without_a_job_or_a_draft_open_questions_leave_it_incomplete() -> None:
    rig = Rig(apply_url=None)
    rig.score()
    rig.adapt()

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None and view.answers is None
    assert view.complete is False


@pytest.mark.parametrize(
    ("result", "answers", "complete"),
    [("ok", "ok", True), ("ok", "failed", False), ("degraded", None, False)],
)
def test_a_finished_job_is_complete_only_when_both_stages_ended_ok(
    result: JobResult, answers: JobResult | None, complete: bool
) -> None:
    rig = Rig()
    rig.complete()
    rig.finished(result, answers)

    assert rig.reader.brief(rig.offer.id).complete is complete


def test_a_finished_job_then_a_cv_imported_again_is_not_complete() -> None:
    rig = Rig()
    rig.complete()
    rig.finished()
    rig.inputs.versions = [cv_version(), cv_version(2)]

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is None and view.job is not None and view.job.result == "ok"
    assert view.complete is False


def test_a_finished_job_then_a_stale_draft_is_not_complete() -> None:
    rig = Rig()
    rig.complete()
    rig.finished()
    rig.draft(labels=("Another question",))

    view = rig.reader.brief(rig.offer.id)

    assert view.answers is not None and all(answer.stale for answer in view.answers.views)
    assert view.complete is False


# --------------------------------------------------------------------------- read discipline


def test_the_brief_calls_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig()
    rig.complete()
    rig.finished()

    def no_call(*args: object, **kwargs: object) -> None:
        raise AssertionError("the Brief called a model")

    monkeypatch.setattr(rig.gateway, "complete", no_call)

    assert rig.reader.brief(rig.offer.id).complete is True


def test_the_latest_job_is_read_before_the_artifacts() -> None:
    rig = Rig()
    rig.complete()
    rig.finished()
    order: list[str] = []

    def job(offer_id: UUID) -> Job | None:
        order.append("job")
        return rig.latest_job(offer_id)

    def outcome(offer: Offer) -> Adaptation | Rejection | None:
        order.append("cv")
        return rig.package.current(offer)

    def answers(
        offer: Offer, resolved: ResolvedList
    ) -> tuple[tuple[AnswerView, ...] | None, AnswerDraft | None]:
        order.append("answers")
        return rig.book.read(offer, resolved)

    reader = BriefReader(
        rig.find,
        rig.scores,
        outcome,
        answers,
        job,
        rig.producers,
        fill=rig.fill,
        page_url=str,
        latest_package=rig.snapshots.latest_for_offer,
    )

    reader.brief(rig.offer.id)

    assert order == ["job", "cv", "answers"]


def test_a_field_list_that_cannot_be_filled_stays_unfilled_and_is_recorded(
    sink: RecordingSink,
) -> None:
    rig = Rig()

    def broken(offer_id: UUID, target: AtsTarget) -> AtsTarget:
        raise RuntimeError("down")

    reader = BriefReader(
        rig.find,
        rig.scores,
        rig.package.current,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=broken,
        page_url=str,
        latest_package=rig.snapshots.latest_for_offer,
    )

    view = reader.brief(rig.offer.id)

    assert view.field_list.ats == "greenhouse"
    assert all(field.value == "" for field in view.field_list.fields)
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.level == "warning"
    assert entry.payload == {"part": "field_list", "error_type": "RuntimeError"}


def test_an_endpoint_on_this_machine_is_marked_local() -> None:
    rig = Rig()
    score_key = rig.score()
    rig.producers.rows = {
        (score_key, "SCORER"): ("openai_compatible", "qwen3", "local-vllm"),
    }
    reader = BriefReader(
        rig.find,
        rig.scores,
        rig.package.current,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=rig.fill,
        page_url=str,
        latest_package=rig.snapshots.latest_for_offer,
        local_endpoints=frozenset({"local-vllm"}),
    )

    marker = reader.brief(rig.offer.id).score
    hosted = rig.reader.brief(rig.offer.id).score

    assert marker is not None and marker.marker is not None
    assert marker.marker.locality == "local"
    assert hosted is not None and hosted.marker is not None
    assert hosted.marker.locality == "hosted"
    assert rig.producers.reads[0] == (score_key, LlmRole.SCORER)


# --------------------------------------------------------------------------- package version


def test_before_the_first_copy_the_cv_has_no_package_version() -> None:
    rig = Rig()
    rig.complete()

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None and view.cv.package_version is None


def test_the_cv_carries_the_latest_frozen_package_version() -> None:
    rig = Rig()
    rig.complete()
    frozen = rig.package.package(rig.offer.id)

    view = rig.reader.brief(rig.offer.id)

    assert frozen.version == 1
    assert view.cv is not None and view.cv.package_version == 1


def test_a_package_version_that_cannot_be_read_is_null_and_recorded(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.complete()
    rig.package.package(rig.offer.id)
    rig.snapshots.fail_read = True

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None and view.cv.package_version is None
    assert view.answers is not None, "the rest of the Brief still renders"
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.level == "warning"
    assert entry.payload == {"part": "package_version", "error_type": "StoreError"}


# --------------------------------------------------------------------------- the Application


def test_the_application_is_identified_and_not_submitted_before_a_mark() -> None:
    rig = Rig()
    rig.complete()

    view = rig.reader.brief(rig.offer.id)

    assert view.application is not None
    assert view.application.status is ApplicationStatus.IDENTIFIED
    assert view.application.submitted is None


def test_a_marked_application_names_the_version_submitted_and_when() -> None:
    rig = Rig()
    rig.complete()
    rig.package.package(rig.offer.id)
    application = rig.applications.for_offer(rig.offer.id)
    assert application is not None
    marked = rig.transitions.mark(application.id, ApplicationAction.MARK_SUBMITTED, 1)

    view = rig.reader.brief(rig.offer.id)

    assert view.application is not None
    assert view.application.status is ApplicationStatus.SUBMITTED_MANUALLY
    assert view.application.submitted is not None
    assert view.application.submitted.package_version == 1
    assert view.application.submitted.at == marked.at


def test_the_application_carries_the_latest_frozen_version_without_a_current_cv() -> None:
    rig = Rig()
    rig.complete()
    rig.package.package(rig.offer.id)
    rig.inputs.versions = [cv_version(), cv_version(2)]  # a new CV: the adaptation is stale

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is None
    assert view.application is not None
    assert view.application.package_version == 1


def test_the_application_has_no_version_before_the_first_copy() -> None:
    rig = Rig()
    rig.complete()

    view = rig.reader.brief(rig.offer.id)

    assert view.application is not None and view.application.package_version is None


def test_an_unreadable_version_leaves_the_application_unversioned_recorded_once(
    sink: RecordingSink,
) -> None:
    rig = Rig()
    rig.complete()
    rig.package.package(rig.offer.id)
    rig.snapshots.fail_read = True

    view = rig.reader.brief(rig.offer.id)

    assert view.application is not None and view.application.package_version is None
    assert view.application.status is ApplicationStatus.IDENTIFIED
    assert [entry.payload["part"] for entry in sink.by_event(PART_FAILED_EVENT)] == [
        "package_version"
    ]


def test_an_offer_not_hydrated_has_no_application_part() -> None:
    rig = Rig(hydrated=False)

    assert rig.reader.brief(rig.offer.id).application is None


def test_a_hydrated_offer_without_an_application_has_no_application_part() -> None:
    rig = Rig()
    rig.applications.applications.clear()

    assert rig.reader.brief(rig.offer.id).application is None


@pytest.mark.parametrize("failing", ["applications", "transitions"])
def test_an_application_that_cannot_be_read_is_null_and_recorded(
    sink: RecordingSink, failing: str
) -> None:
    rig = Rig()
    rig.complete()
    if failing == "applications":
        rig.applications.fail = True
    else:
        rig.transitions.fail_read = True

    view = rig.reader.brief(rig.offer.id)

    assert view.application is None
    assert view.cv is not None, "the rest of the Brief still renders"
    entries = [e for e in sink.by_event(PART_FAILED_EVENT) if e.payload["part"] == "application"]
    assert [entry.payload for entry in entries] == [
        {"part": "application", "error_type": "StoreError"}
    ]


def test_without_the_application_reads_the_brief_has_no_application_part() -> None:
    rig = Rig()
    reader = BriefReader(
        rig.find,
        rig.scores,
        rig.package.current,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=rig.fill,
        page_url=lambda n: PAGE.format(n=n),
        latest_package=rig.snapshots.latest_for_offer,
    )

    assert reader.brief(rig.offer.id).application is None


def test_without_the_submitted_read_the_application_is_shown_unmarked() -> None:
    rig = Rig()
    reader = BriefReader(
        rig.find,
        rig.scores,
        rig.package.current,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=rig.fill,
        page_url=lambda n: PAGE.format(n=n),
        latest_package=rig.snapshots.latest_for_offer,
        application=rig.applications.for_offer,
    )

    view = reader.brief(rig.offer.id)

    assert view.application is not None and view.application.submitted is None


# --------------------------------------------------------------------------- the CV's source (4.3b)

WINNER = "PROPULSE-ENSEMBLE-WINNER Architect of retrieval platforms."
REASON = "no candidate survived: ats dropped: timeout"


class _Fallbacks:
    """The fallbacks by adaptation run key; ``fail`` makes every read raise it."""

    def __init__(self) -> None:
        self.rows: dict[str, EnsembleFallback] = {}
        self.fail: Exception | None = None

    def latest_for(self, adaptation_run_key: str) -> EnsembleFallback | None:
        if self.fail is not None:
            raise self.fail
        return self.rows.get(adaptation_run_key)


def _with_fallbacks(rig: Rig, fallbacks: _Fallbacks) -> BriefReader:
    return BriefReader(
        rig.find,
        rig.scores,
        rig.package.current,
        rig.book.read,
        rig.latest_job,
        rig.producers,
        fill=rig.fill,
        page_url=lambda n: PAGE.format(n=n),
        latest_package=rig.snapshots.latest_for_offer,
        application=rig.applications.for_offer,
        submitted=rig.transitions.submitted,
        fallback=fallbacks.latest_for,
    )


def _fallback(rig: Rig, run_key: str) -> EnsembleFallback:
    return EnsembleFallback(
        id=uuid7(),
        created_at="2026-10-03T08:00:00.000Z",
        offer_id=rig.offer.id,
        adaptation_run_key=run_key,
        reason=REASON,
    )


def _adopt(rig: Rig, baseline_key: str) -> Adaptation:
    """An Ensemble winner (recruiter) stored under the baseline's cache key."""
    [baseline] = [row for row in rig.adaptations.rows if row.run_key == baseline_key]
    won = adapted_document().model_copy(update={"summary": (WINNER,)})
    fields = baseline.model_dump(exclude={"created_at"})
    return rig.adaptations.add(
        NewAdaptation.model_validate(
            fields
            | {
                "run_key": "9" * 16,
                "cv_document": won,
                "source": "ensemble",
                "ensemble_run_id": uuid7(),
                "ensemble_winner": "recruiter",
            }
        )
    )


def test_a_baseline_cv_says_so_and_carries_no_fallback_without_one() -> None:
    rig = Rig()
    rig.complete()
    fallbacks = _Fallbacks()

    view = _with_fallbacks(rig, fallbacks).brief(rig.offer.id)

    assert view.cv is not None
    assert (view.cv.source, view.cv.ensemble_fallback) == ("baseline", None)
    assert rig.reader.brief(rig.offer.id).cv == view.cv  # no reader, no fallback either


def test_an_ensemble_winner_is_the_cv_marked_with_the_winning_adapters_model() -> None:
    rig = Rig()
    _, adapt_key, _ = rig.complete()
    adopted = _adopt(rig, adapt_key)
    rig.producers.rows = {
        **rig.producers.rows,
        (adopted.run_key, "ENSEMBLE_RECRUITER"): ("anthropic", "claude-opus-5"),
    }
    fallbacks = _Fallbacks()
    fallbacks.rows = {adopted.run_key: _fallback(rig, adopted.run_key)}  # never shown for a winner

    view = _with_fallbacks(rig, fallbacks).brief(rig.offer.id)

    assert view.cv is not None
    assert view.cv.source == "ensemble" and view.cv.ensemble_fallback is None
    assert view.cv.cv_document.summary == (WINNER,)
    assert view.cv.marker == ModelMarker(
        provider="anthropic", model="claude-opus-5", locality="hosted"
    )
    assert (adopted.run_key, LlmRole.ENSEMBLE_RECRUITER) in rig.producers.reads


def test_a_baseline_the_ensemble_fell_back_to_carries_its_reason() -> None:
    rig = Rig()
    _, adapt_key, _ = rig.complete()
    fallbacks = _Fallbacks()
    fallbacks.rows = {adapt_key: _fallback(rig, adapt_key)}

    view = _with_fallbacks(rig, fallbacks).brief(rig.offer.id)

    assert view.cv is not None
    assert (view.cv.source, view.cv.ensemble_fallback) == ("baseline", REASON)
    assert view.cv.marker is not None and view.cv.marker.model == "claude-sonnet-5"
    dumped = view.model_dump(mode="json")["cv"]
    assert dumped["source"] == "baseline" and dumped["ensemble_fallback"] == REASON


def test_an_unreadable_fallback_leaves_the_cv_without_its_banner(sink: RecordingSink) -> None:
    rig = Rig()
    rig.complete()
    fallbacks = _Fallbacks()
    fallbacks.fail = StoreUnavailable("PROPULSE-SECRET the store is locked")

    view = _with_fallbacks(rig, fallbacks).brief(rig.offer.id)

    assert view.cv is not None and view.cv.ensemble_fallback is None
    [entry] = sink.by_event(PART_FAILED_EVENT)
    assert entry.payload == {"part": "ensemble_fallback", "error_type": "StoreUnavailable"}
    assert "PROPULSE-SECRET" not in sink.dumps()


def test_a_candidate_chosen_over_the_judges_pick_says_so_story_4_5() -> None:
    rig = Rig()
    _, adapt_key, _ = rig.complete()
    [baseline] = [row for row in rig.adaptations.rows if row.run_key == adapt_key]
    fields = baseline.model_dump(exclude={"created_at"})
    rig.adaptations.add(
        NewAdaptation.model_validate(
            fields
            | {
                "run_key": "8" * 16,
                "source": "ensemble",
                "ensemble_run_id": uuid7(),
                "ensemble_winner": "balanced",
                "ensemble_overridden": True,
            }
        )
    )

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None
    assert (view.cv.source, view.cv.overridden, view.cv.unjudged) == ("ensemble", True, False)
    assert view.model_dump(mode="json")["cv"]["overridden"] is True


def test_a_baseline_or_a_judges_winner_is_not_overridden() -> None:
    rig = Rig()
    rig.complete()

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None and view.cv.overridden is False and view.cv.unjudged is False


def test_a_candidate_chosen_without_a_judge_winner_says_so_story_4_5() -> None:
    rig = Rig()
    _, adapt_key, _ = rig.complete()
    [baseline] = [row for row in rig.adaptations.rows if row.run_key == adapt_key]
    fields = baseline.model_dump(exclude={"created_at"})
    rig.adaptations.add(
        NewAdaptation.model_validate(
            fields
            | {
                "run_key": "7" * 16,
                "source": "ensemble",
                "ensemble_run_id": uuid7(),
                "ensemble_winner": "ats",
                "ensemble_unjudged": True,
            }
        )
    )

    view = rig.reader.brief(rig.offer.id)

    assert view.cv is not None
    assert (view.cv.overridden, view.cv.unjudged) == (False, True)
