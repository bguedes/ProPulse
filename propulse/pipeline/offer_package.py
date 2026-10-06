"""What the API asks of the package (stories 3.1, 3.10A): adapt an Offer's CV, then freeze it.

:meth:`OfferPackage.adapt` runs the adaptation stage synchronously. :meth:`OfferPackage.package`
is Copy Package, the freeze point (AD-28): in one call it reads the current package (the
adapted CV, the answers shown to Bruno, the expected field list with its values), renders both
CV files into the folder of one ``package_version``, assembles the labelled block in the field
list's order, ending with the CV's host path, and writes an immutable
:class:`~propulse.domain.packages.PackageSnapshot` under that version. The block is assembled
here, on the server; the browser only writes it to the clipboard. :meth:`OfferPackage.preview`
assembles the same block for the package page without writing anything: the block and the paths
of the version the next copy would freeze.

Versions count from 1 per Application. A copy whose content (the CV's run key, the answers'
shown texts, the field list's source and read, its values, references and budgets, the target
language: :func:`~propulse.domain.packages.content_equal`) equals the latest snapshot's, and
whose files the exporter would still put at the snapshot's path, reuses that version: no row is
written, and only a missing file of it is written again from the snapshot; an existing file is
never replaced, so the file behind an earlier paste never changes. Any difference freezes
``latest + 1`` in its own folder; an earlier version's files are never touched. When another
copy froze that version first, the latest is read again: reused when its content is this
copy's, else ``latest + 1`` once more. The row is committed only once both files are in place
(the exporter's ``record``): a render failure writes nothing, a failed insert leaves no file, a
failed rename leaves no row. The Application's status is never changed, and no model is called.
Answers are not required: an open question without one is copied as its label and an empty
value. Without an Application, both the copy and the preview are refused. Only what Bruno
reviewed is frozen (Epic 3 retro, S2): a copy is refused, nothing written, while a generation
job of the Offer is queued or running (``GenerationRunning``), and when an asked answer shows a
stale draft, one made for another language or other questions, or stored under another key
than the one a fresh answers run would get now (another adaptation) (``AnswersStale``); an
edited answer is Bruno's own text and never counts. The preview is not refused.

The current adaptation is the newest one stored under the run key the adaptation stage would
use now (:meth:`AdaptStage.cache_key`), which follows the Offer's text, its current
``target_language``, the current CV version and the stage's prompt and CV_ADAPTER chain: an
adaptation of an older CV, in another language, of text pasted since, or made by another
prompt or chain is stale and never packaged. Changing ``adapt.md`` therefore makes every
existing adaptation stale until ``offer adapt`` runs again.

Only gated adaptations are packaged (story 3.4). When no adaptation is stored under that key but
a rejection is, :meth:`OfferPackage.package` refuses with :class:`AdaptationRejected`, and
:meth:`OfferPackage.preview` returns the rejection, for the page to quote its claims. A passed
adaptation under the key always wins over a rejection, a later forced one included. An
adaptation stored with tone flags (story 3.5: it passed the claim check but never the tone
gate) is packaged like any other, and so is one missing matched keywords in its opening (story
3.6); its flags travel on the adaptation, for the page to list them above the Copy button. A
rejection by the language check (story 3.6) is refused like a claim rejection.

Entries: ``package.frozen`` (the version, the snapshot's two file hashes, the field count, the
open questions, those answered, the answers no field carries, and whether a version was
created; the host paths in its detail), ``offer.export_failed``, and
``offer.package_viewed`` when Bruno opens the package page (``rejected`` when it shows a
rejection, its payload the codes of the cause: ``claims_failed`` and ``detected_language``;
otherwise its payload counts the tone flags and missing keywords shown, and gives the CV's
structure: the checks passed, the checks run and the codes of those failed). None carries the
block, the CV, an answer, a claim, a banned phrase or a keyword.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import Adaptation, Rejection
from propulse.domain.answers import (
    AnswerDraft,
    AnswerView,
    answers_stale,
    needs_drafting,
    open_questions,
)
from propulse.domain.applications import Application
from propulse.domain.ats import AtsTarget, FieldKind, with_values
from propulse.domain.auto_generation import AdaptationState
from propulse.domain.components import Component
from propulse.domain.cv_structure import section_regularity
from propulse.domain.export import ExportResult
from propulse.domain.jobs import Job
from propulse.domain.offers import Offer
from propulse.domain.packages import (
    NewPackageSnapshot,
    PackageAnswer,
    PackageBlock,
    PackageContent,
    PackageSnapshot,
    content_equal,
)
from propulse.pipeline.field_lists import ANTICIPATED, FieldLists, ResolvedList
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt import cv_hash
from propulse.ports.adaptation import AdaptationRepository, RejectionRepository
from propulse.ports.applications import ApplicationRepository
from propulse.ports.errors import (
    AdaptationRejected,
    AdaptationStale,
    AnswersStale,
    ExportFailed,
    GenerationRunning,
    NotAdapted,
    OfferHidden,
    OfferNotHydrated,
    PackageVersionTaken,
)
from propulse.ports.export import CvExporter, Place
from propulse.ports.packages import PackageSnapshotRepository

FROZEN_EVENT: Final = "package.frozen"
EXPORT_FAILED_EVENT: Final = "offer.export_failed"
VIEWED_EVENT: Final = "offer.package_viewed"
STATUS_REJECTED: Final = "rejected"
NOT_RECORDED: Final = "the exporter returned without recording the package version"

type Find = Callable[[UUID | int], Offer]
type Adapt = Callable[..., StageResult[Adaptation]]
type CacheKey = Callable[[Offer], str]
type LatestJob = Callable[[UUID], Job | None]
type AnswersCacheKey = Callable[[Offer, AtsTarget], str]
type Answers = Callable[
    [Offer, ResolvedList], tuple[tuple[AnswerView, ...] | None, AnswerDraft | None]
]


@dataclass(frozen=True)
class Package:
    """An Offer's package: the adaptation, its block, and the files of its version.

    Attributes:
        offer: The Offer.
        adaptation: The adaptation packaged.
        block: The clipboard block's text.
        host_path: The version's ``.docx`` host path, the one the block names.
        pdf_host_path: The version's ``.pdf`` host path, beside the ``.docx``.
        version: The package version: frozen, or, for a preview, the one a copy would freeze.
        created: Whether this copy froze a new version; for a preview, whether a copy would.
        file_hash: The written ``.docx``'s hash; ``None`` for a preview, which writes nothing.
        pdf_file_hash: The written ``.pdf``'s hash; ``None`` for a preview.
        snapshot: The snapshot frozen or reused (story 6.5 types from it alone); ``None`` for a
            preview.
    """

    offer: Offer
    adaptation: Adaptation
    block: str
    host_path: str
    pdf_host_path: str
    version: int
    created: bool
    file_hash: str | None = None
    pdf_file_hash: str | None = None
    snapshot: PackageSnapshot | None = None


@dataclass(frozen=True)
class RejectedPackage:
    """An Offer whose adaptation of the current inputs failed the claim check.

    Attributes:
        offer: The Offer.
        rejection: The rejection: the ungated CV, its findings and its drops.
    """

    offer: Offer
    rejection: Rejection


class OfferPackage:
    """Adapts an Offer's CV on demand and packages the current adaptation."""

    def __init__(
        self,
        find: Find,
        adapt: Adapt,
        adaptations: AdaptationRepository,
        exporter: CvExporter,
        *,
        cache_key: CacheKey,
        rejections: RejectionRepository,
        applications: ApplicationRepository,
        answers: Answers,
        snapshots: PackageSnapshotRepository,
        latest_job: LatestJob,
        answers_cache_key: AnswersCacheKey,
        field_lists: FieldLists = ANTICIPATED,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            adapt: The adaptation stage's ``run(offer, force=...)``.
            adaptations: The stored adaptations.
            exporter: Writes a package version's CV files.
            cache_key: The stage's ``cache_key(offer)``: the run key an adaptation of the
                Offer would use now; raises the stage's precondition errors.
            rejections: The stored rejections, shown, never exported.
            applications: The Applications, one per hydrated Offer.
            answers: ``AnswerBook.read``: the answers shown to Bruno and the draft they merge.
            snapshots: The frozen packages.
            latest_job: The Offer's latest generation job, whatever its status, or ``None``;
                a copy is refused while it is queued or running.
            answers_cache_key: The answers stage's ``cache_key(offer)``: the key a fresh
                answers run would get now; a draft stored under another key was written for
                another adaptation (or other inputs), and its unedited answers are stale.
            field_lists: The resolver of the Offer's field list (story 6.4): the block follows
                the observed list when one is stored; anticipated only by default.
        """
        self._find = find
        self._lists = field_lists
        self._adapt = adapt
        self._adaptations = adaptations
        self._exporter = exporter
        self._cache_key = cache_key
        self._rejections = rejections
        self._applications = applications
        self._answers = answers
        self._snapshots = snapshots
        self._latest_job = latest_job
        self._answers_cache_key = answers_cache_key

    def adapt(
        self, ref: UUID | int, *, force: bool = False
    ) -> tuple[Offer, StageResult[Adaptation]]:
        """Adapt the current CV to the Offer ``ref`` now.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferHidden: It is hidden as digest chrome.
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        offer = self._find(ref)
        if offer.is_hidden:  # quick fix QF-1: shown again first
            raise OfferHidden(offer.display_no)
        return offer, self._adapt(offer, force=force)

    def current(self, offer: Offer) -> Adaptation | Rejection | None:
        """The outcome stored under the current key: the adaptation, else a rejection.

        Nothing is written or recorded (story 3.9A reads it for the Brief).

        Returns:
            The newest passed adaptation under the key the adaptation stage would use now,
            else the newest rejection under it, else ``None``.

        Raises:
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        key = self._cache_key(offer)
        found = self._adaptations.latest_cached(key)
        if found is not None:
            return found
        return self._rejections.latest_cached(key)

    def review_state(self, offer: Offer) -> AdaptationState:
        """The Offer's outcome under the current key, for story 9.4's tag.

        ``adapted`` when its adaptation passed and no asked, unedited answer shows a stale draft;
        ``adapted_stale`` when one does; ``rejected`` for a rejection; ``none`` otherwise.
        Nothing is written or recorded.

        Raises:
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        outcome = self.current(offer)
        if outcome is None:
            return "none"
        if not isinstance(outcome, Adaptation):
            return "rejected"
        try:
            self._content(offer, outcome, refuse_stale=True)
        except AnswersStale:
            return "adapted_stale"
        return "adapted"

    def needs_drafting(self, offer: Offer) -> bool:
        """Whether an open question of the Offer's current list lacks a current draft (9.5).

        The same views, draft and key as Copy Package's ``answers_stale``
        (:func:`~propulse.domain.answers.needs_drafting`). Nothing is written or recorded.

        Raises:
            NotAdapted: No passed adaptation is stored under the current key.
            StoreError: The answers could not be read.
        """
        resolved = self._lists.resolve(offer)
        views, draft = self._answers(offer, resolved)
        return needs_drafting(
            views,
            draft,
            open_questions(resolved.target),
            lambda: self._answers_cache_key(offer, resolved.target),
        )

    def _outcome(self, offer: Offer) -> tuple[Offer, Adaptation | Rejection]:
        """The Offer and its outcome under the current key: the adaptation, else a rejection.

        Raises:
            OfferNotHydrated: Its full text is missing.
            OfferNotScored: It has no Score.
            NoCvImported: No CV is imported.
            NotAdapted: It was never adapted.
            AdaptationStale: Every adaptation was made under another run key: another CV
                version, language, Offer text, prompt or chain.
            StoreError: The store could not be read.
        """
        outcome = self.current(offer)
        if outcome is not None:
            return offer, outcome
        if self._adaptations.current(offer.id) is None:
            raise NotAdapted(offer.display_no)
        raise AdaptationStale(offer.display_no)

    def _current(self, offer: Offer) -> tuple[Offer, Adaptation]:
        """The Offer and its gated adaptation of the current inputs, prompt and chain.

        Raises:
            Whatever :meth:`_outcome` raises.
            AdaptationRejected: The outcome under the current key is a rejection.
        """
        offer, outcome = self._outcome(offer)
        if isinstance(outcome, Rejection):
            raise AdaptationRejected(
                offer.display_no,
                claims=outcome.claims_failed,
                language=outcome.detected_language is not None,
            )
        return offer, outcome

    def preview(self, ref: UUID | int) -> Package | RejectedPackage:
        """The block the next copy would freeze, naming its version's files; nothing is written.

        A rejection is returned as it is, for the page to show; it has no block.
        Recorded as Bruno opening the package page.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            Whatever :meth:`_outcome` raises.
            OfferNotHydrated: The Offer has no Application, so no copy could freeze it.
            StoreError: The answers or the snapshots could not be read.
        """
        offer, outcome = self._outcome(self._find(ref))
        if isinstance(outcome, Rejection):
            observability.emit(
                VIEWED_EVENT,
                component=Component.API,
                actor="bruno",
                offer_id=offer.id,
                run_key=outcome.run_key,
                input_hash=cv_hash(outcome.cv_document),
                status=STATUS_REJECTED,
                payload={
                    "claims_failed": outcome.claims_failed,
                    "detected_language": outcome.detected_language,
                },
            )
            return RejectedPackage(offer, outcome)
        adaptation = outcome
        application = self._application(offer)
        content, _ = self._content(offer, adaptation)
        latest = self._snapshots.latest(application.id)
        reused = latest is not None and self._reusable(offer, content, latest)
        version = latest.package_version if reused and latest is not None else _next(latest)
        document = adaptation.cv_document
        host = self._exporter.host_path(offer.id, version, document)
        pdf_host = self._exporter.pdf_host_path(offer.id, version, document)
        structure = section_regularity(document)
        observability.emit(
            VIEWED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            run_key=adaptation.run_key,
            input_hash=cv_hash(document),
            status="ok",
            payload={
                "tone_violations": len(adaptation.tone_violations),
                "missing_keywords": len(adaptation.missing_keywords),
                "structure_passed": structure.passed,
                "structure_checks": structure.checks,
                "structure_failed": list(structure.failed),
            },
        )
        block = _block(content.with_cv_path(host), host)
        return Package(
            offer, adaptation, block, host, pdf_host, version=version, created=not reused
        )

    def package(self, ref: UUID | int) -> Package:
        """Copy Package: freeze the Offer's current package under one version, and answer it.

        Only what Bruno reviewed is frozen (Epic 3 retro, S2): the copy is refused, before
        anything is written, while a generation job of the Offer is queued or running, and when
        an asked answer shows a stale draft (made for another language or other questions); an
        edited answer is Bruno's own text and never stale. When another copy froze the chosen
        version first, the latest is read again: reused when its content equals this copy's,
        else this copy freezes the version after it, once.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            GenerationRunning: A generation job of the Offer is queued or running.
            Whatever :meth:`_current` raises; nothing was then written.
            AnswersStale: An asked, unedited answer shows a stale draft.
            OfferNotHydrated: The Offer has no Application.
            ExportFailed: A file could not be rendered or written; no row was written.
            StoreError: The store could not be read or written, a second lost race included;
                no file of a new version was left.
        """
        offer = self._find(ref)
        self._refuse_while_generating(offer)
        offer, adaptation = self._current(offer)
        application = self._application(offer)
        content, dropped = self._content(offer, adaptation, refuse_stale=True)
        try:
            return self._copy(offer, adaptation, application, content, dropped)
        except PackageVersionTaken:  # another copy froze that version first: read it again
            return self._copy(offer, adaptation, application, content, dropped)

    def _refuse_while_generating(self, offer: Offer) -> None:
        """Refuse the copy while a generation job of the Offer is queued or running.

        Raises:
            GenerationRunning: The Offer's latest job is in flight.
            StoreError: The jobs could not be read; nothing was written.
        """
        job = self._latest_job(offer.id)
        if job is not None and job.in_flight:
            raise GenerationRunning(offer.display_no)

    def _application(self, offer: Offer) -> Application:
        """The Offer's Application; without one, no package can be frozen.

        Raises:
            OfferNotHydrated: The Offer has no Application.
            StoreError: The store could not be read.
        """
        application = self._applications.for_offer(offer.id)
        if application is None:
            raise OfferNotHydrated(offer.display_no)
        return application

    def _copy(
        self,
        offer: Offer,
        adaptation: Adaptation,
        application: Application,
        content: PackageContent,
        dropped: int,
    ) -> Package:
        """Reuse the latest version when nothing changed, else freeze the next one."""
        latest = self._snapshots.latest(application.id)
        if latest is not None and self._reusable(offer, content, latest):
            return self._rewrite(offer, adaptation, latest, dropped)
        return self._freeze(offer, adaptation, application, content, _next(latest), dropped)

    def _reusable(self, offer: Offer, content: PackageContent, latest: PackageSnapshot) -> bool:
        """Whether ``latest`` holds ``content`` and its files are where the exporter puts them.

        A version whose stored path is not the one computed now (the host data directory
        moved) is not reused: its block would name a path its files are not at.
        """
        version, document = latest.package_version, latest.cv_document
        here = self._exporter.host_path(offer.id, version, document)
        return here == latest.docx_host_path and content_equal(content, latest)

    def _content(
        self, offer: Offer, adaptation: Adaptation, *, refuse_stale: bool = False
    ) -> tuple[PackageContent, int]:
        """The package of the current adaptation and answers, and how many answers it drops.

        Its CV file values are ``""``. An answer is dropped when it has text but no open
        question of the field list carries its label (a field no longer asked, included).

        Args:
            offer: The Offer.
            adaptation: Its current adaptation.
            refuse_stale: Refuse when an asked answer shows a stale draft (Copy Package).

        Raises:
            AnswersStale: ``refuse_stale`` and an asked, unedited answer shows a stale draft,
                or a draft stored under another key than the answers stage's current one.
            Whatever the answers stage's ``cache_key`` raises.
            StoreError: The answers could not be read.
        """
        resolved = self._lists.resolve(offer)  # once: the answers, the key and the block agree
        views, draft = self._answers(offer, resolved)
        if refuse_stale and self._stale_answers(offer, views or (), draft, resolved.target):
            raise AnswersStale(offer.display_no)
        shown = {view.field: view.text for view in views or () if view.asked}
        filled = with_values(resolved.target, adaptation.cv_document.header, "")
        fields = tuple(
            field.model_copy(update={"value": shown.get(field.label, "")})
            if field.kind is FieldKind.OPEN_QUESTION
            else field
            for field in filled.fields
        )
        labels = dict.fromkeys(
            field.label for field in fields if field.kind is FieldKind.OPEN_QUESTION
        )
        answers = tuple(PackageAnswer(field=label, text=shown.get(label, "")) for label in labels)
        dropped = sum(1 for view in views or () if view.text.strip() and view.field not in labels)
        content = PackageContent(
            adaptation_run_key=adaptation.run_key,
            answers_run_key=None if draft is None else draft.run_key,
            target_language=adaptation.target_language,
            cv_document=adaptation.cv_document,
            answers=answers,
            field_list=filled.model_copy(update={"fields": fields}),
        )
        return content, dropped

    def _stale_answers(
        self,
        offer: Offer,
        views: tuple[AnswerView, ...],
        draft: AnswerDraft | None,
        target: AtsTarget,
    ) -> bool:
        """Whether an asked, unedited answer shows a stale draft.

        A draft is stale when made for another language or other questions (``view.stale``),
        and when its ``cache_key`` is not the one a fresh answers run would get now: it was
        written for another adaptation, the adaptation having run again alone.
        """
        return answers_stale(views, draft, lambda: self._answers_cache_key(offer, target))

    def _freeze(
        self,
        offer: Offer,
        adaptation: Adaptation,
        application: Application,
        content: PackageContent,
        version: int,
        dropped: int,
    ) -> Package:
        """Write version ``version``'s files and its snapshot, the row committed after them.

        Raises:
            RuntimeError: The exporter returned without recording the version.
        """
        frozen: list[PackageSnapshot] = []

        def record(result: ExportResult, place: Place) -> None:
            versioned = content.with_cv_path(result.host_path)
            snapshot = NewPackageSnapshot(
                **dict(versioned),
                application_id=application.id,
                offer_id=offer.id,
                package_version=version,
                block=_block(versioned, result.host_path),
                docx_host_path=result.host_path,
                docx_hash=result.file_hash,
                pdf_host_path=result.pdf_host_path,
                pdf_hash=result.pdf_file_hash,
            )
            frozen.append(self._snapshots.add(snapshot, before_commit=place))

        try:
            self._exporter.export(
                offer.id, version, content.cv_document, content.target_language, record=record
            )
        except ExportFailed as err:
            _export_failed(offer, adaptation, err)
            raise
        if not frozen:
            raise RuntimeError(NOT_RECORDED)
        return self._frozen(offer, adaptation, frozen[0], created=True, dropped=dropped)

    def _rewrite(
        self, offer: Offer, adaptation: Adaptation, latest: PackageSnapshot, dropped: int
    ) -> Package:
        """Reuse the latest version: write only its missing files; no row is written."""
        try:
            self._exporter.restore(
                offer.id, latest.package_version, latest.cv_document, latest.target_language
            )
        except ExportFailed as err:
            _export_failed(offer, adaptation, err)
            raise
        return self._frozen(offer, adaptation, latest, created=False, dropped=dropped)

    @staticmethod
    def _frozen(
        offer: Offer,
        adaptation: Adaptation,
        snapshot: PackageSnapshot,
        *,
        created: bool,
        dropped: int,
    ) -> Package:
        """Record the frozen version, with the snapshot's own hashes, and answer it."""
        observability.emit(
            FROZEN_EVENT,
            component=Component.PACKAGE_ASSEMBLER,
            offer_id=offer.id,
            run_key=snapshot.adaptation_run_key,
            input_hash=cv_hash(snapshot.cv_document),
            output_hash=snapshot.docx_hash,
            status="ok",
            payload={
                "version": snapshot.package_version,
                "docx_hash": snapshot.docx_hash,
                "pdf_hash": snapshot.pdf_hash,
                "field_count": len(snapshot.field_list.fields),
                "answer_count": len(snapshot.answers),
                "answered_count": sum(1 for answer in snapshot.answers if answer.text.strip()),
                "answers_dropped": dropped,
                "created": created,
            },
            detail={"host_path": snapshot.docx_host_path, "pdf_host_path": snapshot.pdf_host_path},
        )
        return Package(
            offer,
            adaptation,
            snapshot.block,
            snapshot.docx_host_path,
            snapshot.pdf_host_path,
            version=snapshot.package_version,
            created=created,
            file_hash=snapshot.docx_hash,
            pdf_file_hash=snapshot.pdf_hash,
            snapshot=snapshot,
        )


def _export_failed(offer: Offer, adaptation: Adaptation, err: ExportFailed) -> None:
    """Record that the package's files could not be written, by the error's type."""
    observability.emit(
        EXPORT_FAILED_EVENT,
        component=Component.PACKAGE_ASSEMBLER,
        level="error",
        offer_id=offer.id,
        run_key=adaptation.run_key,
        input_hash=cv_hash(adaptation.cv_document),
        status="failed",
        payload=observability.describe_error(err),
    )


def _next(latest: PackageSnapshot | None) -> int:
    """The version after ``latest``: 1 before the first copy."""
    return 1 if latest is None else latest.package_version + 1


def _block(content: PackageContent, host_path: str) -> str:
    """The block's text of ``content``, naming ``host_path`` as the CV file."""
    return PackageBlock.of(content.field_list, content.answers, host_path).text()
