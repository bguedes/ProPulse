"""Reading an Offer's form on Bruno's request (story 6.4): the observed field list, stored.

:meth:`FieldReading.read` is the only caller of the companion's ``read_form`` for an Offer. It
runs only when Bruno presses the Brief's action: selecting an Offer, opening its Brief,
generating or copying never opens a browser (AD-6, AD-30). It refuses, before anything is
called, an Offer whose apply URL is missing, a job board or off the form-host allowlist
(:class:`~propulse.ports.errors.FormNotReadable`, carrying the closed reason of
:func:`propulse.domain.form_keys.form_readability`). Otherwise it asks
:meth:`FormDriving.read_form <propulse.pipeline.form_driving.FormDriving.read_form>`, which
writes 6.1's ``form_driver.read`` entry whatever the outcome.

A read is stored only when it is ``ok``, its controls were not truncated, the page it ended on
is the apply URL's form (a redirect to another host or form stores nothing: ``redirected``),
and at least one field is left after the conversion
(:func:`propulse.domain.observed_fields.observed_target`). The row is keyed by the ATS type,
the employer and the form, and holds only what 6.4 needs
(:func:`~propulse.domain.observed_fields.stored_form`); ``offer.form_observed``
(``field_anticipator``) records it with the ATS, the employer, the form key's hash and the field,
open-question and fact counts: never a label. Any other outcome stores nothing, and the list
shown before stays. A store failure after a good read is ``store_failed`` ("lu, non
enregistré"), never a failed read. When the stored list asks other open questions than the list
shown before (other labels or budgets), the outcome says ``questions_changed``: the drafts
written against the earlier list are stale.

Story 6.6: a read that did not end ``ok`` carries what the Brief's banner needs, derived on the
server: its ``banner`` (:func:`propulse.domain.driver.banner_of`), the closed ``remedy_code``
of the companion's remedy (never its English text), the wall markers and ``refused_as``. A read
types nothing, so its ``empty_count`` is always 0.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum, unique
from typing import Final

from propulse import observability
from propulse.domain.answers import open_questions
from propulse.domain.ats import AtsTarget, FieldKind
from propulse.domain.components import Component
from propulse.domain.driver import (
    DriverStatus,
    FallbackBanner,
    FormRequest,
    ObservedForm,
    RemedyCode,
    WallMarker,
    banner_of,
    remedy_code_of,
)
from propulse.domain.form_keys import FormKey, UnreadableReason, form_key, form_readability
from propulse.domain.observed_fields import observed_target
from propulse.domain.offers import Offer
from propulse.pipeline.field_lists import FieldLists
from propulse.pipeline.form_driving import FormDriving
from propulse.ports.errors import FormNotReadable, StoreError
from propulse.ports.observed_forms import ObservedFormRepository

OBSERVED_EVENT: Final = "offer.form_observed"
MAX_PAYLOAD_TEXT: Final = 200

type Clock = Callable[[], datetime]


def _system_clock() -> datetime:
    return datetime.now(UTC)


@unique
class ReadNote(StrEnum):
    """What an ``ok`` read's outcome adds: why nothing was stored, or what changed."""

    NOT_KEPT = "not_kept"
    """Read, but nothing kept: no field was left, or the controls were cut at the cap."""
    REDIRECTED = "redirected"
    """The page ended on another host or form than the apply URL's."""
    STORE_FAILED = "store_failed"
    """Read, but the list could not be written."""
    QUESTIONS_CHANGED = "questions_changed"
    """Stored, and it asks other open questions than the list shown before."""


@dataclass(frozen=True)
class FormReadOutcome:
    """What a read on request answers.

    Attributes:
        status: The driver's status: ``ok``, or the named stop 6.6 renders.
        field_list: The Offer's field list as the resolver answers it after the read.
        stored: Whether the read was stored as the form's observed list.
        note: What an ``ok`` read adds; ``None`` for a plain stored read or a stop.
        remedy_code: What resolves a ``driver_unavailable``, as a closed code.
        wall_markers: What the wall check saw.
        refused_as: The job board a refused read was refused as.
    """

    status: DriverStatus
    field_list: AtsTarget
    stored: bool
    note: ReadNote | None = None
    remedy_code: RemedyCode | None = None
    wall_markers: tuple[WallMarker, ...] = ()
    refused_as: str | None = None

    @property
    def banner(self) -> FallbackBanner | None:
        """How the Brief renders a status other than ``ok``; derived, never stored."""
        return banner_of(self.status)

    @property
    def empty_count(self) -> int:
        """The fields left empty: a read types nothing, so always 0."""
        return 0


def storable(form: ObservedForm) -> bool:
    """Whether a read may be stored: ``ok`` and its controls not cut at the cap."""
    return form.status is DriverStatus.OK and not form.controls_truncated


def redirected(form: ObservedForm, key: FormKey) -> bool:
    """Whether the page the controls were read on is not the form ``key`` names."""
    return form.page_url is not None and form_key(form.page_url) != key


def _questions(target: AtsTarget) -> list[tuple[str, int]]:
    return [(q.label, q.char_budget) for q in open_questions(target)]


class FieldReading:
    """Reads an Offer's form through the audited driver service and stores the observed list."""

    def __init__(
        self,
        driving: FormDriving,
        observed: ObservedFormRepository,
        lists: FieldLists,
        *,
        clock: Clock = _system_clock,
    ) -> None:
        """Wire the action.

        Args:
            driving: The audited form driving service (story 6.1).
            observed: The stored observed lists.
            lists: The resolver, for the Offer's list before and after the read.
            clock: The current UTC time, for ``observed_at``.
        """
        self._driving = driving
        self._observed = observed
        self._lists = lists
        self._clock = clock

    def read(self, offer: Offer) -> FormReadOutcome:
        """Read the form behind ``offer``'s apply URL, and store what it observed.

        Raises:
            FormNotReadable: The apply URL is missing, a job board or off the allowlist;
                nothing was called.
        """
        readability = form_readability(offer.apply_url)
        key = form_key(offer.apply_url)
        if not readability.readable or key is None or offer.apply_url is None:
            reason = (readability.reason or UnreadableReason.NOT_ALLOWLISTED).value
            raise FormNotReadable(offer.display_no, reason, readability.board)
        before = self._lists.current(offer)
        form = self._driving.read_form(FormRequest(url=offer.apply_url), offer_id=offer.id)
        if not storable(form):
            note = ReadNote.NOT_KEPT if form.status is DriverStatus.OK else None
            return FormReadOutcome(
                form.status,
                before,
                stored=False,
                note=note,
                remedy_code=remedy_code_of(form.remedy),
                wall_markers=form.wall_markers,
                refused_as=form.refused_as,
            )
        if redirected(form, key):
            return FormReadOutcome(form.status, before, stored=False, note=ReadNote.REDIRECTED)
        target = observed_target(form, key.ats, observability.format_timestamp(self._clock()))
        if not target.fields:
            return FormReadOutcome(form.status, before, stored=False, note=ReadNote.NOT_KEPT)
        try:
            self._observed.add(key, offer_id=offer.id, target=target, form=form)
        except StoreError:  # read, not recorded: the list shown before stays, and it says so
            return FormReadOutcome(form.status, before, stored=False, note=ReadNote.STORE_FAILED)
        self._record(offer, key, target)
        changed = _questions(before) != _questions(target)
        note = ReadNote.QUESTIONS_CHANGED if changed else None
        return FormReadOutcome(form.status, self._lists.current(offer), stored=True, note=note)

    @staticmethod
    def _record(offer: Offer, key: FormKey, target: AtsTarget) -> None:
        kinds = [field.kind for field in target.fields]
        observability.emit(
            OBSERVED_EVENT,
            component=Component.FIELD_ANTICIPATOR,
            actor="bruno",
            offer_id=offer.id,
            status="stored",
            payload={
                "ats": key.ats.value,
                "employer": key.employer[:MAX_PAYLOAD_TEXT],
                "form_key_hash": key.hash,
                "fields": len(kinds),
                "open_questions": kinds.count(FieldKind.OPEN_QUESTION),
                "facts": kinds.count(FieldKind.FACT),
            },
        )
