"""The Application Brief's read (story 3.9A): one read of everything the Brief shows.

:class:`BriefReader` assembles a :class:`~propulse.domain.brief.BriefView` from the store
alone: no model call, no write, no network, so the Brief works offline once generation is done.
The Offer's Score, its current adaptation (the one the package page would show, found through
the adapt stage's cache key by :meth:`OfferPackage.current`) or the rejection under that key,
its merged answers (the same merge as the Offer detail's), its filled field list, its latest
job, its latest frozen package version (story 3.10B; read once, shown beside the adaptation
and, whether or not a current adaptation exists, on the Application, Epic 3 retro S3), and its
Application's status with what Bruno marked submitted (story 3.11), whether a pre-fill may
run and the latest one's outcome (story 6.5). Each
model-produced part is marked with the provider and model the cost ledger names for the
artifact's run key and producing role (``SCORER``, ``CV_ADAPTER``, ``ANSWER_DRAFTER``; for an
adopted Ensemble winner, the winning adapter's role). The CV says which source wrote it,
``baseline`` or ``ensemble`` (story 4.3b), whether Bruno chose it over the Judge's winner
(``overridden``, story 4.5) or on a run without one (``unjudged``), and a baseline the
Ensemble fell back to carries the recorded reason.

The latest job is read first, then the artifacts: each read is its own transaction, and a
stage's artifact commits before its job finishes, so a job seen finished always finds its
artifacts.

Only the Offer itself must be read: its failure is raised. Any other part that cannot be read
(the Score, the adaptation, the answers, the job, a marker, the package version, the
Application) is ``None``,
and a field list that cannot be filled stays unfilled; each is recorded as
``offer.brief_part_failed``, a warning, with the part's name and the error's type only. An Offer
not hydrated has no adaptation, and one refused by its other preconditions (not scored, no CV)
is simply ``None``. A job that cannot be read leaves the Brief incomplete. No entry carries CV,
Offer or answer text.
"""

from collections.abc import Callable, Collection
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import Adaptation, Rejection, is_hydrated
from propulse.domain.answers import AnswerDraft, AnswerView, answers_stale, open_questions
from propulse.domain.applications import Application, ApplicationTransition
from propulse.domain.ats import AtsTarget
from propulse.domain.brief import (
    BriefAnswers,
    BriefApplication,
    BriefCv,
    BriefJob,
    BriefRejection,
    BriefScore,
    BriefSubmitted,
    BriefView,
    ModelMarker,
    is_complete,
)
from propulse.domain.components import Component
from propulse.domain.cv_structure import section_regularity
from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.ensemble_adoption import EnsembleFallback
from propulse.domain.form_keys import form_readability
from propulse.domain.jobs import Job
from propulse.domain.llm import LlmRole
from propulse.domain.offers import Offer
from propulse.domain.packages import PackageSnapshot
from propulse.domain.scoring import OfferScore
from propulse.domain.sent_question import SentQuestion
from propulse.pipeline.field_lists import ANTICIPATED, FieldLists, ResolvedList
from propulse.pipeline.prefill import PrefillState
from propulse.ports.cost import ModelProducers
from propulse.ports.errors import AdaptationError, NoCvImported, OfferNotScored, ScoringError
from propulse.ports.scoring import ScoreRepository

PART_FAILED_EVENT: Final = "offer.brief_part_failed"
PRECONDITIONS: Final = (OfferNotScored, NoCvImported)
"""What refuses a hydrated Offer's adaptation key: the Brief then has no CV, and nothing failed."""

type Find = Callable[[UUID | int], Offer]
type Outcome = Callable[[Offer], Adaptation | Rejection | None]
type Answers = Callable[
    [Offer, ResolvedList], tuple[tuple[AnswerView, ...] | None, AnswerDraft | None]
]
type LatestJob = Callable[[UUID], Job | None]
type Fill = Callable[[UUID, AtsTarget], AtsTarget]
type PageUrl = Callable[[int], str]
type LatestPackage = Callable[[UUID], PackageSnapshot | None]
type ApplicationOf = Callable[[UUID], Application | None]
type SubmittedOf = Callable[[UUID], ApplicationTransition | None]
type FallbackOf = Callable[[str], EnsembleFallback | None]
type PrefillStateOf = Callable[[Offer, AtsTarget], PrefillState]
type AnswersKey = Callable[[Offer, AtsTarget], str]
type SentQuestionOf = Callable[[Offer], SentQuestion | None]


class _Unread:
    """A part that could not be read, told apart from one that does not exist."""


UNREAD: Final = _Unread()


class BriefReader:
    """Reads an Offer's Application Brief from the store."""

    def __init__(
        self,
        find: Find,
        scores: ScoreRepository,
        outcome: Outcome,
        answers: Answers,
        latest_job: LatestJob,
        producers: ModelProducers,
        *,
        fill: Fill,
        page_url: PageUrl,
        latest_package: LatestPackage,
        application: ApplicationOf | None = None,
        submitted: SubmittedOf | None = None,
        local_endpoints: Collection[str] = frozenset(),
        fallback: FallbackOf | None = None,
        field_lists: FieldLists = ANTICIPATED,
        prefill_state: PrefillStateOf | None = None,
        answers_key: AnswersKey | None = None,
        sent_question: SentQuestionOf | None = None,
    ) -> None:
        """Wire the reader.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound`` or ``StoreError``.
            scores: The Scores.
            outcome: ``OfferPackage.current``: the adaptation, else the rejection, under the
                adapt stage's current key; raises its preconditions' errors.
            answers: ``AnswerBook.read``: the merged answers and the latest draft.
            latest_job: The Offer's latest job, whatever its status, or ``None``.
            producers: The cost ledger's read of which model produced a run.
            fill: Fills a field list's values from the confirmed CV.
            page_url: The package page of an Offer's number.
            latest_package: The Offer's latest frozen package, or ``None`` before its first
                copy (``PackageSnapshotRepository.latest_for_offer``).
            application: The Offer's Application, or ``None`` before its first hydration
                (``ApplicationRepository.for_offer``); without it, the Brief's ``application``
                is ``None``.
            submitted: An Application's ``mark_submitted`` transition, or ``None``
                (``ApplicationTransitionRepository.submitted``); without it, none is shown.
            local_endpoints: The ``providers.toml`` endpoints on this machine, whose markers
                are ``local``.
            fallback: The latest Ensemble fallback against an adaptation's run key
                (``EnsembleFallbackRepository.latest_for``); without it, none is shown.
            field_lists: The resolver of the Offer's field list: observed when a read of its
                form is stored, else anticipated (story 6.4); anticipated only by default.
            prefill_state: Whether a pre-fill may run and the latest one's outcome
                (``PrefillStates.state``, story 6.5, the reader the detail shares), which never
                raises; without it, both are ``None``.
            answers_key: The answers stage's ``cache_key(offer, target)``, for the shared
                ``answers_stale`` rule (story 9.2): a draft of another adaptation is stale too;
                without it, or when it cannot be computed, only the views decide.
            sent_question: ``SentQuestions.question`` (story 9.6), which never raises; without
                it, the Brief asks nothing.
        """
        self._find = find
        self._scores = scores
        self._outcome = outcome
        self._answers = answers
        self._latest_job = latest_job
        self._producers = producers
        self._fill = fill
        self._page_url = page_url
        self._latest_package = latest_package
        self._application_of = application
        self._submitted_of = submitted
        self._local_endpoints = frozenset(local_endpoints)
        self._fallback_of = fallback
        self._lists = field_lists
        self._prefill_state = prefill_state
        self._answers_key = answers_key
        self._sent_question = sent_question

    def brief(self, ref: UUID | int) -> BriefView:
        """The Brief of the Offer ``ref``.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            StoreError: The Offer could not be read.
        """
        offer = self._find(ref)
        job = self._job(offer)  # first: artifacts commit before their job finishes
        score = self._score(offer)
        outcome = self._current(offer)
        version = self._package_version(offer) if is_hydrated(offer) else None
        cv = self._cv(offer, outcome, version) if isinstance(outcome, Adaptation) else None
        resolved = self._lists.resolve(offer)  # once: every part reads the same list
        prefill = (
            None if self._prefill_state is None else self._prefill_state(offer, resolved.target)
        )
        views, draft = self._drafted(offer, resolved)
        questions = bool(open_questions(resolved.target))
        current_draft = (
            draft is not None and views is not None and not any(view.stale for view in views)
        )
        return BriefView(
            display_no=offer.display_no,
            title=offer.title,
            company=offer.company,
            location=offer.location,
            hydration=offer.hydration,
            apply_url=offer.apply_url,
            score=score,
            cv=cv,
            rejection=self._rejection(offer, outcome) if isinstance(outcome, Rejection) else None,
            answers=None if views is None else self._with_marker(offer, views, draft),
            field_list=self._field_list(offer, resolved.target),
            form_readability=form_readability(offer.apply_url),
            job=None if isinstance(job, _Unread) else job,
            complete=not isinstance(job, _Unread)
            and is_complete(
                job, adapted=cv is not None, questions=questions, current_draft=current_draft
            ),
            application=self._application(offer, version),
            prefill_readiness=None if prefill is None else prefill.readiness,
            latest_prefill=None if prefill is None else prefill.latest,
            prefill_step=None if prefill is None else prefill.step,
            prefill_review=None if prefill is None else prefill.review,
            prefill_drafting_failed=prefill is not None and prefill.drafting_failed,
            answers_stale=views is not None
            and answers_stale(views, draft, lambda: self._current_answers_key(offer, resolved)),
            sent_question=None if self._sent_question is None else self._sent_question(offer),
        )

    def _current_answers_key(self, offer: Offer, resolved: ResolvedList) -> str | None:
        """The key a fresh answers run would get now; ``None`` when unknown (no adaptation)."""
        if self._answers_key is None:
            return None
        try:
            return self._answers_key(offer, resolved.target)
        except Exception as err:  # unknowable: the views alone decide; only the type
            if not isinstance(err, AdaptationError | NoCvImported | ScoringError):
                _record(offer, "answers_key", err)
            return None

    def _field_list(self, offer: Offer, target: AtsTarget) -> AtsTarget:
        try:
            return self._fill(offer.id, target)
        except Exception as err:  # the list still shows, its values empty; only the type
            _record(offer, "field_list", err)
            return target

    def _score(self, offer: Offer) -> BriefScore | None:
        try:
            score: OfferScore | None = self._scores.current([offer.id]).get(offer.id)
        except Exception as err:  # the Brief still answers; only the type is recorded
            _record(offer, "score", err)
            return None
        if score is None:
            return None
        return BriefScore(
            score=score.score,
            band=score.band,
            rationale=score.rationale,
            matched=score.matched,
            missed=score.missed,
            target_language=score.target_language,
            marker=self._marker(offer, score.run_key, LlmRole.SCORER),
        )

    def _current(self, offer: Offer) -> Adaptation | Rejection | None:
        if not is_hydrated(offer):
            return None
        try:
            return self._outcome(offer)
        except PRECONDITIONS:
            return None
        except Exception as err:  # the Brief still answers; only the type is recorded
            _record(offer, "cv", err)
            return None

    def _cv(self, offer: Offer, adaptation: Adaptation, version: int | None) -> BriefCv:
        winner = adaptation.ensemble_winner
        role = LlmRole.CV_ADAPTER if winner is None else EnsembleAdapter(winner).role
        return BriefCv(
            cv_document=adaptation.cv_document,
            target_language=adaptation.target_language,
            created_at=adaptation.created_at,
            tone_violations=adaptation.tone_violations,
            missing_keywords=adaptation.missing_keywords,
            section_regularity=section_regularity(adaptation.cv_document),
            marker=self._marker(offer, adaptation.run_key, role),
            package_url=self._page_url(offer.display_no),
            package_version=version,
            source=adaptation.source,
            ensemble_fallback=None if adaptation.adopted else self._fallback(offer, adaptation),
            overridden=adaptation.ensemble_overridden,
            unjudged=adaptation.ensemble_unjudged,
        )

    def _fallback(self, offer: Offer, adaptation: Adaptation) -> str | None:
        if self._fallback_of is None:
            return None
        try:
            found = self._fallback_of(adaptation.run_key)
        except Exception as err:  # the CV still shows, without its banner; only the type
            _record(offer, "ensemble_fallback", err)
            return None
        return None if found is None else found.reason

    def _package_version(self, offer: Offer) -> int | None:
        try:
            latest = self._latest_package(offer.id)
        except Exception as err:  # the Brief still shows, unversioned; only the type is recorded
            _record(offer, "package_version", err)
            return None
        return None if latest is None else latest.package_version

    def _application(self, offer: Offer, version: int | None) -> BriefApplication | None:
        if self._application_of is None or not is_hydrated(offer):
            return None
        try:
            application = self._application_of(offer.id)
            if application is None:
                return None
            marked = None if self._submitted_of is None else self._submitted_of(application.id)
        except Exception as err:  # the footer shows no status; only the type is recorded
            _record(offer, "application", err)
            return None
        submitted = (
            None
            if marked is None or marked.package_version is None
            else BriefSubmitted(package_version=marked.package_version, at=marked.at)
        )
        return BriefApplication(
            status=application.status, submitted=submitted, package_version=version
        )

    def _rejection(self, offer: Offer, rejection: Rejection) -> BriefRejection:
        return BriefRejection(
            claims_failed=rejection.claims_failed,
            detected_language=rejection.detected_language,
            findings=len(rejection.findings),
            drops=len(rejection.drops),
            package_url=self._page_url(offer.display_no),
        )

    def _drafted(
        self, offer: Offer, resolved: ResolvedList
    ) -> tuple[tuple[AnswerView, ...] | None, AnswerDraft | None]:
        if not is_hydrated(offer):
            return None, None
        try:
            return self._answers(offer, resolved)
        except Exception as err:  # the Brief still answers; only the type is recorded
            _record(offer, "answers", err)
            return None, None

    def _with_marker(
        self, offer: Offer, views: tuple[AnswerView, ...], draft: AnswerDraft | None
    ) -> BriefAnswers:
        marker = (
            None if draft is None else self._marker(offer, draft.run_key, LlmRole.ANSWER_DRAFTER)
        )
        return BriefAnswers(views=views, marker=marker)

    def _job(self, offer: Offer) -> BriefJob | _Unread | None:
        try:
            job = self._latest_job(offer.id)
        except Exception as err:  # the Brief still answers, incomplete; only the type
            _record(offer, "job", err)
            return UNREAD
        return None if job is None else BriefJob.of(job)

    def _marker(self, offer: Offer, run_key: str, role: LlmRole) -> ModelMarker | None:
        try:
            found = self._producers.producer(run_key, role)
        except Exception as err:  # the part still shows, unmarked; only the type is recorded
            _record(offer, f"marker.{role.value}", err)
            return None
        return None if found is None else ModelMarker.of(found, self._local_endpoints)


def _record(offer: Offer, part: str, err: Exception) -> None:
    """Record that ``part`` of the Offer's Brief could not be read, by the error's type."""
    observability.emit(
        PART_FAILED_EVENT,
        component=Component.API,
        level="warning",
        offer_id=offer.id,
        status="failed",
        payload={"part": part} | observability.describe_error(err),
    )
