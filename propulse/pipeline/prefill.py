"""The pre-fill on Bruno's request (story 6.5): freeze first, type from the snapshot, then stop.

:meth:`Prefill.run` is the only caller of the companion's ``fill_form``. It runs only when Bruno
presses ``Pré-remplir le formulaire`` on the Brief; selecting an Offer, opening its Brief,
generating or copying never fills anything (AD-6, AD-30). One pre-fill per Application runs at a
time: a second press while one runs is refused (:class:`~propulse.ports.errors.PrefillInProgress`)
before anything is frozen. Then, in this order:

1. an Application marked submitted, or moved past it, is refused
   (:class:`~propulse.ports.errors.AlreadySubmitted`); so is one whose latest pre-fill ended
   ``page_acted`` until Bruno says he checked the employer's site
   (:class:`~propulse.ports.errors.CheckEmployerSite`, story 6.6): a second fill could send the
   form twice. :meth:`Prefill.acknowledge` records that check;
2. the apply URL must lead to an allowlisted form (6.4's ``form_readability``), else
   :class:`~propulse.ports.errors.FormNotReadable` with its closed reason;
3. the Offer's field list must have been read from the form, else
   :class:`~propulse.ports.errors.FormNotRead`: an anticipated list is never filled. A store that
   could not answer the list is :class:`~propulse.ports.errors.StoreUnavailable`, never "not
   read";
4. Copy Package's own freeze runs (:meth:`OfferPackage.package
   <propulse.pipeline.offer_package.OfferPackage.package>`): the latest version is reused when
   its content, its field list's read (source, host, time) and its references and budgets equal
   the live ones, else ``latest + 1`` is frozen against the current read; every refusal Copy
   Package has propagates unchanged and calls nothing (AD-28: one freeze point, decision 2);
5. the snapshot's list must name the key's LATEST stored read (its time and host), whose
   controls are then read back (``form_of``); otherwise
   :class:`~propulse.ports.errors.FormChanged` (a re-read landed between the freeze and now),
   and nothing is typed; pressing again freezes against that read, so it never loops;
6. each of the version's files is checked against its snapshot's hash on disk, and
   :func:`~propulse.domain.prefill.plan_from_snapshot` builds the plan from that snapshot alone;
7. with no entry, or when the freeze outran its bound
   (:data:`~propulse.domain.prefill.FREEZE_BOUND_SECONDS`), the driver is not called; otherwise
   :meth:`FormDriving.fill_form <propulse.pipeline.form_driving.FormDriving.fill_form>` types it,
   which writes 6.1's ``form_driver.filled`` entry, and hands the window over; the plan
   carries a fresh opaque ``fill_ref`` (story 9.6), kept in the outcome, under which the
   companion's ``status`` reports that window open or closed;
8. the :class:`~propulse.domain.prefill.PrefillOutcome` is persisted, recorded as
   ``application.prefilled`` (``package_assembler``: the version, the status and the counts,
   never a label nor a value) and returned. A store failure while persisting it is recorded as
   ``application.prefill_not_recorded``, and the outcome is still returned: the window is
   already open, and Bruno must see what was typed.

It never changes the Application's status, writes no transition row and touches no clipboard:
``submitted_manually`` is reached only by Bruno's own mark (AD-17, story 3.11).

:class:`PrefillStates` is the one reader of whether the action may run
(:func:`~propulse.domain.prefill.prefill_readiness`) and of the Application's latest outcome,
for the Brief and the Offer detail alike.
"""

import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from uuid import UUID, uuid4

from propulse import observability
from propulse.domain.adaptation import Adaptation, Rejection
from propulse.domain.answers import AnswerDraft
from propulse.domain.applications import Application
from propulse.domain.ats import AtsTarget, Confidence
from propulse.domain.components import Component
from propulse.domain.driver import DriverStatus, FillResult, ObservedForm, request_host
from propulse.domain.form_keys import FormKey, UnreadableReason, form_key, form_readability
from propulse.domain.jobs import Job
from propulse.domain.offers import Offer
from propulse.domain.packages import PackageSnapshot, same_read
from propulse.domain.prefill import (
    FREEZE_BOUND_SECONDS,
    CvFormat,
    PrefillOutcome,
    PrefillReadiness,
    is_submitted,
    needs_site_check,
    outcome_of,
    plan_from_snapshot,
    prefill_readiness,
)
from propulse.domain.prefill_press import (
    NO_DRAFTING,
    DraftingRecord,
    DraftingState,
    PrefillReview,
    PrefillStep,
    drafting_state,
)
from propulse.pipeline.field_lists import FieldLists
from propulse.pipeline.form_driving import FormDriving
from propulse.pipeline.offer_package import Package
from propulse.ports.errors import (
    AlreadySubmitted,
    CheckEmployerSite,
    FormChanged,
    FormNotRead,
    FormNotReadable,
    NoCvImported,
    OfferNotHydrated,
    OfferNotScored,
    PrefillInProgress,
    StoreUnavailable,
)
from propulse.ports.observed_forms import ObservedFormRepository
from propulse.ports.prefills import PrefillRepository

PREFILLED_EVENT: Final = "application.prefilled"
ACKNOWLEDGED_EVENT: Final = "application.prefill_site_checked"
NOT_RECORDED_EVENT: Final = "application.prefill_not_recorded"
STATE_FAILED_EVENT: Final = "offer.prefill_state_failed"
NOT_FROZEN: Final = "Copy Package returned no snapshot"
LIST_UNREAD: Final = "the stored field list of the Offer's form could not be read"
STATUS_NOT_DRIVEN: Final = "not_driven"
"""The audit status of a pre-fill that stopped before the driver: nothing to type."""
PRECONDITIONS: Final = (OfferNotHydrated, OfferNotScored, NoCvImported)
"""What refuses an Offer's adaptation key: not adapted, and nothing failed."""

type Find = Callable[[UUID | int], Offer]
type Freeze = Callable[[UUID | int], Package]
type Clock = Callable[[], datetime]
type Monotonic = Callable[[], float]
type Outcome = Callable[[Offer], Adaptation | Rejection | None]
type LatestJob = Callable[[UUID], Job | None]
type ApplicationOf = Callable[[UUID], Application | None]
type FileHashes = Callable[[PackageSnapshot], Mapping[CvFormat, str | None]]
type LatestDraft = Callable[[UUID], AnswerDraft | None]
type Complete = Callable[[Offer], bool]
type FillRefMint = Callable[[], str]


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _new_fill_ref() -> str:
    """A fill's opaque reference: random, names nothing (story 9.6)."""
    return uuid4().hex


def intact_files(snapshot: PackageSnapshot, hashes: Mapping[CvFormat, str | None]) -> set[CvFormat]:
    """The version's files whose hash on disk is still the one ``snapshot`` recorded."""
    recorded = {CvFormat.DOCX: snapshot.docx_hash, CvFormat.PDF: snapshot.pdf_hash}
    return {kind for kind, value in recorded.items() if value and hashes.get(kind) == value}


class _Locks:
    """One non-blocking lock per Offer (one Application each): a second press never queues."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._held: set[UUID] = set()

    @contextmanager
    def held(self, offer: Offer) -> Iterator[None]:
        with self._guard:
            if offer.id in self._held:
                raise PrefillInProgress(offer.display_no)
            self._held.add(offer.id)
        try:
            yield
        finally:
            with self._guard:
                self._held.discard(offer.id)


class Prefill:
    """Freezes the Offer's package, types it into the form from that snapshot, and stops."""

    def __init__(
        self,
        find: Find,
        freeze: Freeze,
        lists: FieldLists,
        observed: ObservedFormRepository,
        driving: FormDriving,
        prefills: PrefillRepository,
        *,
        application: ApplicationOf,
        file_hashes: FileHashes,
        clock: Clock = _system_clock,
        monotonic: Monotonic = time.monotonic,
        freeze_bound: float = FREEZE_BOUND_SECONDS,
        fill_ref: FillRefMint = _new_fill_ref,
    ) -> None:
        """Wire the operation.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            freeze: Copy Package's ``OfferPackage.package``: reuses or freezes, with its
                refusals.
            lists: The resolver of the Offer's field list (story 6.4).
            observed: The stored observed lists, for the controls of the snapshot's read.
            driving: The audited form driving service (story 6.1).
            prefills: Where each outcome is kept.
            application: The Offer's Application, or ``None``; a submitted one is refused.
            file_hashes: The short hash of each of a snapshot's files as on disk now.
            clock: The current UTC time, for the outcome's ``at``.
            monotonic: A monotonic clock, in seconds, for the freeze bound.
            freeze_bound: How long the freeze may take before the driver is no longer called.
            fill_ref: Mints each fill's opaque reference (story 9.6): a random hex id.
        """
        self._find = find
        self._freeze = freeze
        self._lists = lists
        self._observed = observed
        self._driving = driving
        self._prefills = prefills
        self._application = application
        self._file_hashes = file_hashes
        self._clock = clock
        self._monotonic = monotonic
        self._freeze_bound = freeze_bound
        self._fill_ref = fill_ref
        self._locks = _Locks()

    def run(self, ref: UUID | int) -> PrefillOutcome:
        """Pre-fill the form of the Offer ``ref`` from its frozen package, and hand it over.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            PrefillInProgress: A pre-fill of the same Application is running.
            AlreadySubmitted: The Application was marked submitted, or moved past it.
            FormNotReadable: The apply URL is missing, a job board or off the allowlist.
            FormNotRead: The Offer's list was not read from its form.
            StoreUnavailable: The stored list could not be read.
            FormChanged: The frozen list does not name the form's latest stored read.
            Whatever Copy Package's freeze raises; nothing reached the driver then.
        """
        offer = self._find(ref)
        with self._locks.held(offer):
            return self._run(offer)

    def held(self, offer: Offer) -> AbstractContextManager[None]:
        """The Offer's one pre-fill lock, held for a whole press (story 9.5: read, then fill).

        Raises:
            PrefillInProgress: A pre-fill or a press of the same Application is running.
        """
        return self._locks.held(offer)

    def admit(self, offer: Offer) -> FormKey:
        """The checks before anything opens: not submitted, no pending site check, readable.

        Returns:
            The Offer's form key.

        Raises:
            AlreadySubmitted: The Application was marked submitted, or moved past it.
            CheckEmployerSite: The latest pre-fill ended ``page_acted``, unacknowledged.
            FormNotReadable: The apply URL is missing, a job board or off the allowlist.
            StoreError: The Application or its outcomes could not be read.
        """
        application = self._application(offer.id)
        if application is not None and is_submitted(application.status):
            raise AlreadySubmitted(offer.display_no)
        if application is not None:
            latest = self._prefills.latest(application.id)
            acknowledged = self._prefills.acknowledged(application.id)
            if needs_site_check(latest, acknowledged=acknowledged):
                raise CheckEmployerSite(offer.display_no)
        return self._readable(offer)

    def now(self) -> datetime:
        """The operation's current UTC time (its clock)."""
        return self._clock()

    def record_drafting(self, offer: Offer, job_id: UUID, observed_at: str) -> None:
        """Record that a press stopped for drafting: its answers-only job, for which read.

        Raises:
            StoreError: The Application could not be read, or the record written.
        """
        application = self._application(offer.id)
        if application is None:
            return
        at = observability.format_timestamp(self._clock())
        record = DraftingRecord(job_id=job_id, observed_at=observed_at, at=at)
        self._prefills.record_drafting(application.id, offer_id=offer.id, record=record)

    def run_held(self, offer: Offer) -> PrefillOutcome:
        """:meth:`run` for a caller already holding :meth:`held` (the press, story 9.5)."""
        return self._run(offer)

    def acknowledge(self, ref: UUID | int) -> bool:
        """Record that Bruno checked the employer's site after a ``page_acted`` pre-fill.

        Only a pending check is recorded; anything else records nothing.

        Returns:
            Whether an acknowledgement was appended.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            StoreError: The outcomes could not be read, or the row written.
        """
        offer = self._find(ref)
        application = self._application(offer.id)
        if application is None or is_submitted(application.status):
            return False
        latest = self._prefills.latest(application.id)
        acknowledged = self._prefills.acknowledged(application.id)
        if latest is None or not needs_site_check(latest, acknowledged=acknowledged):
            return False
        at = observability.format_timestamp(self._clock())
        self._prefills.acknowledge(
            application.id, offer_id=offer.id, package_version=latest.package_version, at=at
        )
        observability.emit(
            ACKNOWLEDGED_EVENT,
            component=Component.PACKAGE_ASSEMBLER,
            actor="bruno",
            offer_id=offer.id,
            status="site_checked",
            payload={"version": latest.package_version},
        )
        return True

    def _run(self, offer: Offer) -> PrefillOutcome:
        key = self.admit(offer)
        resolved = self._lists.resolve(offer).target
        if resolved.fallback:
            raise StoreUnavailable(LIST_UNREAD)
        if resolved.source is not Confidence.OBSERVED:
            raise FormNotRead(offer.display_no)
        started = self._monotonic()
        snapshot = self._frozen(offer)
        controls = self._controls(offer, key, snapshot)
        intact = self._intact(snapshot)
        apply_url = offer.apply_url or ""
        planned = plan_from_snapshot(snapshot, controls, apply_url, intact=intact)
        result: FillResult | None = None
        fill_ref: str | None = None
        if planned.plan.entries:
            if self._monotonic() - started > self._freeze_bound:
                result = FillResult(host=request_host(apply_url), status=DriverStatus.DEADLINE)
            else:
                fill_ref = self._fill_ref()  # opaque: the companion reports its window under it
                plan = planned.plan.model_copy(update={"fill_ref": fill_ref})
                result = self._driving.fill_form(plan, offer_id=offer.id)
        at = observability.format_timestamp(self._clock())
        outcome = outcome_of(
            snapshot.application_id, snapshot.package_version, planned, result, at, fill_ref
        )
        self._keep(offer, outcome)
        return outcome

    @staticmethod
    def _readable(offer: Offer) -> FormKey:
        """The Offer's form key, when its form may be driven.

        Raises:
            FormNotReadable: It may not; the closed reason is carried.
        """
        readability = form_readability(offer.apply_url)
        key = form_key(offer.apply_url)
        if readability.readable and key is not None:
            return key
        reason = readability.reason or UnreadableReason.NOT_ALLOWLISTED
        raise FormNotReadable(offer.display_no, reason.value, readability.board)

    def _frozen(self, offer: Offer) -> PackageSnapshot:
        """Copy Package's freeze: the reused or newly frozen snapshot."""
        snapshot = self._freeze(offer.id).snapshot
        if snapshot is None:
            raise RuntimeError(NOT_FROZEN)
        return snapshot

    def _controls(self, offer: Offer, key: FormKey, snapshot: PackageSnapshot) -> ObservedForm:
        """The stored controls of the key's latest read, which the snapshot's list must name.

        Raises:
            FormChanged: The list is not observed, or is not the key's latest read.
            StoreError: The observed lists could not be read.
        """
        target = snapshot.field_list
        latest = self._observed.latest(key)
        if (
            target.source is not Confidence.OBSERVED
            or latest is None
            or latest.observed_at is None
            or not same_read(target, latest)
        ):
            raise FormChanged(offer.display_no)
        form = self._observed.form_of(key, latest.observed_at)
        if form is None or form.host != latest.observed_host:
            raise FormChanged(offer.display_no)
        return form

    def _intact(self, snapshot: PackageSnapshot) -> set[CvFormat]:
        """The version's files still as frozen; an unreadable disk leaves none (recorded)."""
        try:
            return intact_files(snapshot, self._file_hashes(snapshot))
        except Exception as err:  # no file is uploaded then: each is skipped file_changed
            observability.emit(
                STATE_FAILED_EVENT,
                component=Component.PACKAGE_ASSEMBLER,
                level="warning",
                offer_id=snapshot.offer_id,
                status="failed",
                payload={"part": "file_hashes", **observability.describe_error(err)},
            )
            return set()

    def _keep(self, offer: Offer, outcome: PrefillOutcome) -> None:
        """Persist and record ``outcome``; a store failure is recorded, never raised."""
        recorded = True
        try:
            self._prefills.add(outcome, offer_id=offer.id)
        except Exception as err:  # the window is open: the outcome is still answered
            recorded = False
            observability.emit(
                NOT_RECORDED_EVENT,
                component=Component.PACKAGE_ASSEMBLER,
                level="error",
                actor="bruno",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
        status = STATUS_NOT_DRIVEN if outcome.status is None else outcome.status.value
        observability.emit(
            PREFILLED_EVENT,
            component=Component.PACKAGE_ASSEMBLER,
            level="info" if outcome.handed_over or outcome.status is None else "warning",
            actor="bruno",
            offer_id=offer.id,
            status=status,
            payload={
                "version": outcome.package_version,
                "status": status,
                "filled": len(outcome.filled),
                "declined": len(outcome.declined),
                "skipped": len(outcome.skipped),
                "not_attempted": len(outcome.not_attempted),
                "submit_controls_untouched": len(outcome.submit_controls),
                "handed_over": outcome.handed_over,
                "recorded": recorded,
            },
        )


@dataclass(frozen=True)
class PrefillState:
    """Whether the pre-fill may run, and what the last one did.

    Attributes:
        readiness: Ready, or the closed reason it is not.
        latest: The Application's latest outcome; ``None`` before the first or when unread.
        step: Which button the Brief shows (story 9.5): ``Pré-remplir`` (read, then fill) or
            ``Remplir le formulaire`` (fill against the latest read, after the review).
        review: The questions the press's own drafting job wrote, while the fill waits.
        drafting_failed: That job ended without a draft for every asked question: the Brief
            says so, and the next press reuses the read and drafts again.
    """

    readiness: PrefillReadiness
    latest: PrefillOutcome | None
    step: PrefillStep = PrefillStep.READ_THEN_FILL
    review: PrefillReview | None = None
    drafting_failed: bool = False


class PrefillStates:
    """Reads an Offer's pre-fill readiness and latest outcome; never writes, never raises."""

    def __init__(
        self,
        outcome: Outcome,
        latest_job: LatestJob,
        application: ApplicationOf,
        prefills: PrefillRepository,
        *,
        latest_draft: LatestDraft | None = None,
        complete: Complete | None = None,
        clock: Clock = _system_clock,
    ) -> None:
        """Wire the reader.

        Args:
            outcome: ``OfferPackage.current``: the adaptation, else the rejection, under the
                current key; raises its preconditions' errors.
            latest_job: The Offer's latest generation job, or ``None``.
            application: The Offer's Application, or ``None``.
            prefills: The pre-fill outcomes.
            latest_draft: The Offer's latest answers draft, or ``None`` (story 9.5).
                Without it, the step is always ``read_then_fill``.
            complete: Whether every asked question of the Offer has a current draft
                (``not OfferPackage.needs_drafting``), to judge a ``degraded`` drafting job.
            clock: The current UTC time, for the 30-day read advice.
        """
        self._outcome = outcome
        self._latest_job = latest_job
        self._application = application
        self._prefills = prefills
        self._latest_draft = latest_draft
        self._complete = complete
        self._clock = clock

    def state(self, offer: Offer, target: AtsTarget) -> PrefillState:
        """The Offer's readiness, against its resolved list ``target``, and its latest outcome."""
        application = self._read_application(offer)
        latest = self._latest(offer, application)
        readiness = prefill_readiness(
            submitted=application is not None and is_submitted(application.status),
            site_check=self._site_check(offer, application, latest),
            readable=form_readability(offer.apply_url).readable,
            generating=self._generating(offer),
            adapted=self._adapted(offer),
        )
        drafting = self.drafting(offer, target, application, latest)
        return PrefillState(readiness, latest, drafting.step, drafting.review, drafting.failed)

    def drafting(
        self,
        offer: Offer,
        target: AtsTarget,
        application: Application | None,
        latest: PrefillOutcome | None,
    ) -> DraftingState:
        """Where the press's own drafting stands (story 9.5); never raises.

        Anything unread, or a stored time that does not parse, falls back to ``read_then_fill``
        with nothing to review, and is recorded once.
        """
        if application is None or self._latest_draft is None:
            return NO_DRAFTING
        read_at = target.observed_at if target.source is Confidence.OBSERVED else None
        try:
            record = self._prefills.latest_drafting(application.id)
            if record is None or read_at is None or record.observed_at != read_at:
                return NO_DRAFTING
            return drafting_state(
                read_at=read_at,
                record=record,
                filled_at=None if latest is None else latest.at,
                job=self._latest_job(offer.id),
                draft=self._latest_draft(offer.id),
                complete=lambda: self._complete is not None and self._complete(offer),
                now=self._clock(),
            )
        except Exception as err:  # unread or unparsable: Pré-remplir reads again; the type only
            _record(offer, "prefill_step", err)
            return NO_DRAFTING

    def _site_check(
        self, offer: Offer, application: Application | None, latest: PrefillOutcome | None
    ) -> bool:
        """Whether a ``page_acted`` pre-fill awaits Bruno's check; unread fails closed."""
        if application is None or latest is None:
            return False
        try:
            acknowledged = self._prefills.acknowledged(application.id)
        except Exception as err:  # unread: the check stays pending; only the type is recorded
            _record(offer, "acknowledged", err)
            acknowledged = False
        return needs_site_check(latest, acknowledged=acknowledged)

    def _read_application(self, offer: Offer) -> Application | None:
        try:
            return self._application(offer.id)
        except Exception as err:  # unread: not submitted, no latest; only the type is recorded
            _record(offer, "application", err)
            return None

    def _latest(self, offer: Offer, application: Application | None) -> PrefillOutcome | None:
        if application is None:
            return None
        try:
            return self._prefills.latest(application.id)
        except Exception as err:  # the reader still answers; only the type is recorded
            _record(offer, "latest_prefill", err)
            return None

    def _adapted(self, offer: Offer) -> bool:
        try:
            return isinstance(self._outcome(offer), Adaptation)
        except PRECONDITIONS:
            return False
        except Exception as err:  # unread counts as not adapted; only the type is recorded
            _record(offer, "adaptation", err)
            return False

    def _generating(self, offer: Offer) -> bool:
        try:
            job = self._latest_job(offer.id)
        except Exception as err:  # unread counts as not running; only the type is recorded
            _record(offer, "job", err)
            return False
        return job is not None and job.in_flight


def _record(offer: Offer, part: str, err: Exception) -> None:
    observability.emit(
        STATE_FAILED_EVENT,
        component=Component.PACKAGE_ASSEMBLER,
        level="warning",
        offer_id=offer.id,
        status="failed",
        payload={"part": part, **observability.describe_error(err)},
    )
