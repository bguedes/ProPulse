"""One ``Pré-remplir`` press reads the form, then fills it (story 9.5).

:meth:`PrefillFlow.press` is what the Brief's one button calls. It composes 6.4's read
(:meth:`FieldReading.read <propulse.pipeline.field_reading.FieldReading.read>`: its window opens,
the form is read, the window closes) and 6.5's fill (:meth:`Prefill.run_held
<propulse.pipeline.prefill.Prefill.run_held>`: the package frozen or reused, a new window filled
and handed over) in the container's pipeline, in one request. The companion's protocol is
unchanged: ``status``, ``read_form`` and ``fill_form`` only, and the read's window is closed
before the fill's opens (the driver's one-window slot), so one window is open at a time. The
6.5 per-Application lock covers the whole press: a second press, or a pre-fill, waits for none
and is refused (``PrefillInProgress``).

Before anything opens, the press is refused as 6.5 refuses it (already submitted, a pending
employer-site check, an unreadable apply URL) and as the Brief's readiness says
(:class:`~propulse.pipeline.prefill.PrefillStates`): a generation running, or no package
(``NotAdapted``: ``Générez d'abord le dossier.``). Then:

1. the form is read; when the press's own drafting of the latest read failed and that read is
   within the 30-day advice, it is reused instead (no new window, story 9.5). A read that did
   not end ``ok``, or stored nothing, ends the press (``read_stopped``): the 6.6 banner shows,
   nothing is frozen or filled;
2. when an open question of the stored read has no current draft (new or changed, Copy
   Package's own rule: :meth:`OfferPackage.needs_drafting
   <propulse.pipeline.offer_package.OfferPackage.needs_drafting>`), nothing is frozen and
   nothing is filled: an answers-only job (9.2, never the CV adaptation) drafts only those, the
   press records which job drafts for which read (a drafting record, append-only), and it ends
   ``drafting`` with the job's id. The fill waits for Bruno's review and his next click,
   ``Remplir le formulaire``. A job of the other scope already in flight refuses the press
   (``GenerationRunning``): it drafts nothing of its own;
3. otherwise the package is frozen or reused and the form filled (``filled``), with every 6.5
   rule: the latest read, the snapshot, the hashes, ``accept``, and 6.6's ``page_acted`` check.

``step=fill`` (``Remplir le formulaire``) fills against the latest read, with no re-read, when
the server's step (:func:`~propulse.domain.prefill_press.drafting_state`) is ``fill``: the
press's own job drafted for that read, no fill since, and the read within the 30-day advice.
Otherwise it reads first, as ``Pré-remplir`` does, so ``form_not_read`` cannot be reached from
the Brief. Either way, an asked question still without a current draft sends the press back to
drafting: no undrafted question is ever filled.

:class:`LockedReading` is the Brief's ``Relire le formulaire``: the 6.4 read under the same
per-Application lock, so it never runs during a press.

Each press is recorded once, as ``application.prefill_requested`` (``package_assembler``,
actor ``bruno``), a refused one included (a press already running, an unknown Offer): the step,
how it ended, the read's and the fill's statuses and counts, the answers-only job's id, and the
ids of the entries the press wrote (6.1's ``form_driver.read`` and ``form_driver.filled``, 6.4's
``offer.form_observed``, 6.5's ``application.prefilled``): ids, statuses and counts only, never
a label or a value. A window opens only on this press: selecting an Offer, opening its
Brief, a generation or a read of another Offer opens none (AD-30 as amended).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.answers import open_questions
from propulse.domain.ats import AtsTarget
from propulse.domain.components import Component
from propulse.domain.driver import DriverStatus
from propulse.domain.jobs import ANSWERS_ONLY, JobStarted
from propulse.domain.offers import Offer
from propulse.domain.prefill import PrefillOutcome, PrefillReadiness
from propulse.domain.prefill_press import PrefillStep, PressResult, read_is_fresh
from propulse.observability import AuditEntry
from propulse.pipeline.field_lists import FieldLists
from propulse.pipeline.field_reading import OBSERVED_EVENT, FieldReading, FormReadOutcome
from propulse.pipeline.form_driving import FILLED_EVENT, READ_EVENT
from propulse.pipeline.prefill import PREFILLED_EVENT, STATUS_NOT_DRIVEN, Prefill, PrefillState
from propulse.ports.errors import FormNotRead, GenerationRunning, NotAdapted

REQUESTED_EVENT: Final = "application.prefill_requested"
REFUSED: Final = "refused"
NOT_READ: Final = "not_read"
REUSED: Final = "reused"
CORRELATED: Final[dict[str, str]] = {
    READ_EVENT: "read_entry",
    OBSERVED_EVENT: "observed_entry",
    FILLED_EVENT: "filled_entry",
    PREFILLED_EVENT: "prefilled_entry",
}
"""The entries a press correlates, by event, and the payload key that names each one's id."""

type Find = Callable[[UUID | int], Offer]
type StateOf = Callable[[Offer, AtsTarget], PrefillState]
type NeedsDrafting = Callable[[Offer], bool]
type StartAnswers = Callable[[Offer], JobStarted]


@dataclass(frozen=True)
class PrefillPress:
    """How one press ended.

    Attributes:
        offer_id: The Offer pressed for.
        step: What the press did: read then fill, or fill against the latest read.
        result: ``filled``, ``drafting`` or ``read_stopped``.
        read: The read's outcome; ``None`` when the press used the latest read (``fill``, or a
            read reused after a failed drafting).
        prefill: The fill's outcome, when the press filled.
        job: The answers-only job drafting the questions, when ``drafting``: its id, its scope,
            and whether it joined (``joined``) or waits behind (``queued_after``) a job.
    """

    offer_id: UUID
    step: PrefillStep
    result: PressResult
    read: FormReadOutcome | None = None
    prefill: PrefillOutcome | None = None
    job: JobStarted | None = None


class PrefillFlow:
    """Reads an Offer's form, then fills it, or stops for drafting; one press at a time."""

    def __init__(
        self,
        find: Find,
        reading: FieldReading,
        prefill: Prefill,
        lists: FieldLists,
        state: StateOf,
        *,
        needs_drafting: NeedsDrafting,
        start_answers: StartAnswers,
    ) -> None:
        """Wire the press.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            reading: The 6.4 read, audited, which stores the observed list.
            prefill: The 6.5 fill, its lock and its checks.
            lists: The resolver of the Offer's field list.
            state: ``PrefillStates.state``: the Brief's readiness and step, the one rule.
            needs_drafting: ``OfferPackage.needs_drafting``: whether an asked question has no
                current draft.
            start_answers: Starts the Offer's answers-only job (9.2): ``GenerationService.start``
                with ``scope="answers"``.
        """
        self._find = find
        self._reading = reading
        self._prefill = prefill
        self._lists = lists
        self._state = state
        self._needs_drafting = needs_drafting
        self._start_answers = start_answers

    def press(
        self, ref: UUID | int, *, step: PrefillStep = PrefillStep.READ_THEN_FILL
    ) -> PrefillPress:
        """Read the Offer's form, then fill it; or fill against the latest read (``fill``).

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            PrefillInProgress: A press, a read or a pre-fill of the same Application runs.
            AlreadySubmitted, CheckEmployerSite, FormNotReadable: As 6.5; nothing opened.
            GenerationRunning: A generation job of the Offer is in flight; nothing opened.
            NotAdapted: The Offer has no package yet; nothing opened.
            Whatever the read, the answers-only start or the fill raises (6.5's refusals).
        """
        offer: Offer | None = None
        with observability.collecting() as entries:
            try:
                offer = self._find(ref)
                with self._prefill.held(offer):
                    pressed = self._press(offer, step)
            except Exception as err:  # recorded once, then raised unchanged
                _requested(offer, step, None, tuple(entries), err)
                raise
            _requested(offer, step, pressed, tuple(entries), None)
            return pressed

    def acknowledge(self, ref: UUID | int) -> bool:
        """Record Bruno's employer-site check after ``page_acted``; see ``Prefill.acknowledge``."""
        return self._prefill.acknowledge(ref)

    def _press(self, offer: Offer, step: PrefillStep) -> PrefillPress:
        self._prefill.admit(offer)
        target = self._lists.resolve(offer).target
        state = self._state(offer, target)
        _refuse(offer, state.readiness)
        if step is PrefillStep.FILL and state.step is PrefillStep.FILL:
            return self._fill(offer, PrefillStep.FILL, None, target.observed_at)
        if state.drafting_failed and _fresh(target.observed_at, self._prefill.now()):
            return self._fill(offer, PrefillStep.READ_THEN_FILL, None, target.observed_at)
        read = self._reading.read(offer)
        if read.status is not DriverStatus.OK or not read.stored:
            return PrefillPress(
                offer.id, PrefillStep.READ_THEN_FILL, PressResult.READ_STOPPED, read=read
            )
        return self._fill(offer, PrefillStep.READ_THEN_FILL, read, read.field_list.observed_at)

    def _fill(
        self,
        offer: Offer,
        step: PrefillStep,
        read: FormReadOutcome | None,
        observed_at: str | None,
    ) -> PrefillPress:
        """Draft what has no current draft, else freeze and fill: never an undrafted question.

        Raises:
            FormNotRead: No stored read names the questions to draft (never on a stored read).
            GenerationRunning: A job of the other scope is in flight; it drafts nothing here.
        """
        if self._needs_drafting(offer):
            if observed_at is None:
                raise FormNotRead(offer.display_no)
            started = self._start_answers(offer)
            if started.scope != ANSWERS_ONLY:
                raise GenerationRunning(offer.display_no)
            self._prefill.record_drafting(offer, started.job_id, observed_at)
            return PrefillPress(offer.id, step, PressResult.DRAFTING, read=read, job=started)
        outcome = self._prefill.run_held(offer)
        return PrefillPress(offer.id, step, PressResult.FILLED, read=read, prefill=outcome)

    def read(self, offer: Offer) -> FormReadOutcome:
        """The 6.4 read under the press's lock (``Relire le formulaire``).

        Raises:
            PrefillInProgress: A press or a pre-fill of the same Application is running.
            FormNotReadable: As 6.4; nothing was called.
        """
        with self._prefill.held(offer):
            return self._reading.read(offer)


class LockedReading:
    """``Relire le formulaire``: the 6.4 read, refused while a press of the Offer runs."""

    def __init__(self, flow: PrefillFlow) -> None:
        """Wrap ``flow``'s locked read."""
        self._flow = flow

    def read(self, offer: Offer) -> FormReadOutcome:
        """Read ``offer``'s form; see :meth:`PrefillFlow.read`."""
        return self._flow.read(offer)


def _fresh(observed_at: str | None, now: datetime) -> bool:
    """Whether a read made at ``observed_at`` is within the advice; unparsable is not fresh."""
    if observed_at is None:
        return False
    try:
        return read_is_fresh(observed_at, now)
    except ValueError:
        return False


def _refuse(offer: Offer, readiness: PrefillReadiness) -> None:
    """Refuse what the Brief's readiness names and 6.5's own checks did not: nothing opens.

    Raises:
        GenerationRunning: A generation job of the Offer is in flight.
        NotAdapted: The Offer has no package yet.
    """
    if readiness is PrefillReadiness.GENERATION_RUNNING:
        raise GenerationRunning(offer.display_no)
    if readiness is PrefillReadiness.NOT_ADAPTED:
        raise NotAdapted(offer.display_no)


def _requested(
    offer: Offer | None,
    asked: PrefillStep,
    pressed: PrefillPress | None,
    entries: Sequence[AuditEntry],
    refused: Exception | None,
) -> None:
    """Record the press once: ids, statuses and counts, never a label or a value."""
    payload: dict[str, str | int | bool | None] = {"asked": asked.value}
    if pressed is None:
        payload["result"] = REFUSED
        payload |= observability.describe_error(refused or RuntimeError())
    else:
        payload |= _press_payload(pressed)
    for entry in entries:
        key = CORRELATED.get(entry.event)
        if key is not None:
            payload[key] = str(entry.id)
    observability.emit(
        REQUESTED_EVENT,
        component=Component.PACKAGE_ASSEMBLER,
        level="info" if pressed is not None else "warning",
        actor="bruno",
        offer_id=None if offer is None else offer.id,
        status=REFUSED if pressed is None else pressed.result.value,
        payload=payload,
    )


def _press_payload(pressed: PrefillPress) -> dict[str, str | int | bool | None]:
    read, outcome = pressed.read, pressed.prefill
    payload: dict[str, str | int | bool | None] = {
        "step": pressed.step.value,
        "result": pressed.result.value,
        "read_status": (NOT_READ if pressed.step is PrefillStep.FILL else REUSED)
        if read is None
        else read.status.value,
        "read_stored": read is not None and read.stored,
    }
    if read is not None:
        payload["fields"] = len(read.field_list.fields)
        payload["open_questions"] = len(open_questions(read.field_list))
    if pressed.job is not None:
        payload["job_id"] = str(pressed.job.job_id)
        payload["job_joined"] = pressed.job.joined
        payload["job_queued_after"] = pressed.job.queued_after
    if outcome is not None:
        payload["version"] = outcome.package_version
        payload["fill_status"] = (
            STATUS_NOT_DRIVEN if outcome.status is None else outcome.status.value
        )
        payload["filled"] = len(outcome.filled)
        payload["empty"] = outcome.empty_count
    return payload
