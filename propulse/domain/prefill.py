"""The pre-fill (story 6.5): a fill plan built from a frozen package alone, and its outcome.

:func:`plan_from_snapshot` turns a :class:`~propulse.domain.packages.PackageSnapshot`'s field
list, values included, into the :class:`~propulse.domain.driver.FillPlan` the driver types, and
one :class:`SkippedField` per field it leaves out. It is a pure function of the snapshot, the
stored controls of the read that produced the snapshot's observed list, and the apply URL: live
answers, the live CV and the live field list never reach it (AD-28).

**The threshold is exact** (decision 1; ADR-0008, AD-30). A field is planned only when its
6.4 ``reference`` names a stored control whose cleaned label (6.4's duplicate suffix aside) is the
field's label and whose kind is compatible with the field's (:func:`compatible`: an email into
an email or text input, a link into a URL or text input, an open question into a text input or a
text area, the CV into a file input...). A number or date control takes only a value that parses
as one. A choice, a fact or an unanswered question has no value and is never typed. Nothing
fuzzy, no slot guessing, and an anticipated list is never planned. A value is never shortened,
joined or reworded: one over the control's observed budget, or with a line break bound for a
single-line control, is skipped. A wrong box with a right answer is worse than a blank.

Each entry carries the stored control's own label and kind, so the driver's ``control_changed``
check compares against what the read saw. The CV goes in the format the file input accepts
(``accept``: the ``.docx`` first, else the ``.pdf``), and only when that file's hash on disk is
still the one its snapshot recorded.

:class:`PrefillOutcome` is what the Brief and the audit keep of a pre-fill: where each value
went (label and reference), what the driver declined, what the plan skipped and what the driver
never reached because it stopped first, each field exactly once, with their closed reasons,
the submit controls left untouched, the page's own actions and the walls.
It never holds a typed value. Story 6.6 adds what the Brief renders, derived on every
read and never stored: the ``banner`` of a status other than ``ok``
(:data:`~propulse.domain.driver.FALLBACK_BANNERS`) and the ``empty_count`` of fields left
empty (declined, skipped and not attempted together); and the closed ``remedy_code`` of a
``driver_unavailable``, never the companion's English text. :func:`prefill_readiness` is the
server's one rule for whether the Brief's action may run.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum, unique
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from propulse.domain.applications import ApplicationStatus
from propulse.domain.ats import (
    OBSERVED_AT_FORMAT,
    Confidence,
    ExpectedField,
    FieldKind,
    ValueSlot,
    is_cv_file,
)
from propulse.domain.driver import (
    MAX_ENTRIES,
    MAX_LABEL_LENGTH,
    MAX_URL_LENGTH,
    MAX_VALUE_LENGTH,
    ControlKind,
    DeclinedControl,
    DriverStatus,
    FallbackBanner,
    FilledControl,
    FillEntry,
    FillPlan,
    FillRef,
    FillResult,
    Label,
    ObservedControl,
    ObservedForm,
    PageAction,
    Reference,
    RemedyCode,
    SubmitControl,
    WallMarker,
    WidgetRole,
    banner_of,
    remedy_code_of,
)
from propulse.domain.observed_fields import DUPLICATE_SUFFIX, clean_label

if TYPE_CHECKING:  # packages imports offers, which imports this module's outcome
    from propulse.domain.packages import PackageSnapshot

FREEZE_BOUND_SECONDS: Final = 60.0
"""The longest Copy Package's freeze (two renderings and their writes) may take within a
pre-fill: past it, the driver is not called and the outcome is ``deadline``."""
DRIVER_BOUND_SECONDS: Final = 180.0
"""The container's driver client timeout (``adapters.driver.client.DRIVER_TIMEOUT_SECONDS``,
kept equal by a test): the companion's own 150 s deadline comes first."""
PREFILL_MARGIN_SECONDS: Final = 10.0
PREFILL_BOUND_SECONDS: Final = FREEZE_BOUND_SECONDS + DRIVER_BOUND_SECONDS + PREFILL_MARGIN_SECONDS
"""The bound of one pre-fill on the server; the app's own timeout is set above it."""
BEFORE_SUBMISSION: Final = frozenset(
    {ApplicationStatus.IDENTIFIED, ApplicationStatus.PACKAGE_READY}
)
"""The statuses a pre-fill may run in: any later one means Bruno marked the application sent."""

TEXT_WIDGETS: Final = frozenset({WidgetRole.TEXTBOX, WidgetRole.EDITABLE})
"""The custom widgets an open question's answer may go into (the driver still declines them)."""
MULTILINE_CONTROLS: Final = frozenset({ControlKind.TEXTAREA})
"""The native controls a value with a line break may be typed into."""
_CONTROLS_BY_FIELD: Final[Mapping[FieldKind, frozenset[ControlKind]]] = {
    FieldKind.IDENTITY: frozenset({ControlKind.TEXT}),
    FieldKind.LINK: frozenset({ControlKind.URL, ControlKind.TEXT}),
    FieldKind.OPEN_QUESTION: frozenset({ControlKind.TEXT, ControlKind.TEXTAREA}),
    FieldKind.FILE: frozenset({ControlKind.FILE}),
}
_CONTROLS_BY_SLOT: Final[Mapping[ValueSlot, frozenset[ControlKind]]] = {
    ValueSlot.EMAIL: frozenset({ControlKind.EMAIL, ControlKind.TEXT}),
    ValueSlot.PHONE: frozenset({ControlKind.TEL, ControlKind.TEXT, ControlKind.NUMBER}),
}
_CONTACT_CONTROLS: Final = frozenset({ControlKind.TEXT})
"""A contact field with no email or phone slot goes into a plain text input only."""
_LINE_BREAK: Final = re.compile("[\r\n\v\f\x85  ]")
_NUMBER: Final = re.compile(r"^[+-]?[0-9]+(?:\.[0-9]+)?$")
_SUFFIXED: Final = re.compile(
    DUPLICATE_SUFFIX.replace("(", r"\(").replace(")", r"\)").replace("{number}", r"[0-9]+") + "$"
)
DOCX_TYPES: Final = frozenset(
    {
        ".docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/*",
        "*/*",
    }
)
"""The ``accept`` tokens that admit the ``.docx``."""
PDF_TYPES: Final = frozenset({".pdf", "application/pdf", "application/*", "*/*"})
"""The ``accept`` tokens that admit the ``.pdf``."""
DERIVED_FIELDS: Final = frozenset({"banner", "empty_count"})
"""The outcome's fields computed on every read (story 6.6): never stored, ignored on load."""


@unique
class CvFormat(StrEnum):
    """The two files a package version exports (AD-20): the ``.docx`` first, then the ``.pdf``."""

    DOCX = "docx"
    PDF = "pdf"


@unique
class PlanSkip(StrEnum):
    """Why a field was left out of the plan before the driver saw it: a closed set."""

    NOT_OBSERVED = "not_observed"
    """The snapshot's list is anticipated: never filled."""
    NOT_MAPPED = "not_mapped"
    """No reference, a reference the read does not hold, or another label or kind."""
    NO_VALUE = "no_value"
    """The snapshot holds nothing for it: a fact, a choice or an unanswered question."""
    OVER_BUDGET = "over_budget"
    """The value is longer than the control's observed ``maxlength`` (``0`` included)."""
    MULTILINE_VALUE = "multiline_value"
    """A value with a line break, bound for a single-line control."""
    UNLABELLED = "unlabelled"
    """The read found no label for it."""
    NOT_A_CV_FILE = "not_a_cv_file"
    """A file field without the CV slot (a cover letter): only the CV is uploaded."""
    KIND_MISMATCH = "kind_mismatch"
    """A number or date control whose frozen value is not a number or an ISO date."""
    FILE_TYPE_NOT_ACCEPTED = "file_type_not_accepted"
    """The file control's ``accept`` admits neither the ``.docx`` nor the ``.pdf``."""
    FILE_CHANGED = "file_changed"
    """The version's file on disk no longer has the hash its snapshot recorded."""
    PLAN_FULL = "plan_full"
    """The plan already holds its maximum number of entries."""


@unique
class PrefillReadiness(StrEnum):
    """Whether the Brief's ``Pré-remplir`` may run, or the closed reason not.

    Story 9.5: the press reads the form first, so an unread form is no reason any more.
    """

    READY = "ready"
    ALREADY_SUBMITTED = "already_submitted"
    CHECK_EMPLOYER_SITE = "check_employer_site"
    """The latest pre-fill ended ``page_acted``: the page may have sent the form, and Bruno has
    not yet said he checked the employer's site (story 6.6). A second fill could send twice."""
    FORM_NOT_READABLE = "form_not_readable"
    NOT_ADAPTED = "not_adapted"
    """No package: no current passed adaptation (``Générez d'abord le dossier.``)."""
    GENERATION_RUNNING = "generation_running"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SkippedField(_Frozen):
    """A field of the snapshot the plan left empty, and why; never its value."""

    label: Label
    reference: Reference | None = None
    reason: PlanSkip


class PlannedField(_Frozen):
    """A planned entry the driver never reached (it stopped first); never its value."""

    label: Label
    reference: Reference


@dataclass(frozen=True)
class PrefillPlan:
    """What the driver is asked to type, and every field left out of it.

    Attributes:
        plan: The fill plan; its values come from the snapshot alone. Never persisted.
        skipped: One entry per field left out, in the field list's order.
    """

    plan: FillPlan
    skipped: tuple[SkippedField, ...]


class PrefillOutcome(_Frozen):
    """What a pre-fill did: where, what was declined, skipped or not reached; never a value.

    Every field of the snapshot is in exactly one of ``filled``, ``declined``, ``skipped`` and
    ``not_attempted`` (a model invariant, by reference; by label for a skip without one). The
    driver's free-text ``remedy`` is not kept, only its closed ``remedy_code``: an outcome
    carries no free text but the page-acted notice. ``banner`` and ``empty_count`` are derived
    on every read and never stored (:data:`DERIVED_FIELDS`); outcomes stored before story 6.6
    load with no ``not_attempted`` and no ``remedy_code``.

    Attributes:
        application_id: The Application it filled the form for.
        package_version: The frozen version it typed from.
        status: The driver's status; ``None`` when the operation stopped before the driver
            (nothing to type).
        filled: Each control set, by label and reference (an upload names its file).
        declined: Each entry the driver left alone, with its reason.
        skipped: Each field the plan left out, with its reason.
        not_attempted: Each planned entry the driver never reached, because it stopped first.
        submit_controls: The submit-like controls found, all untouched.
        submit_controls_truncated: Whether that list was cut at its cap.
        page_actions: What the page itself did during the fill.
        notice: What a fill the page acted on says, plainly.
        wall_markers: What the wall check saw.
        refused_as: The job board a refused fill was refused as.
        remedy_code: What resolves a ``driver_unavailable``, as a closed code.
        handed_over: The window was left open with Bruno (the driver ended ``ok``).
        at: When it ended; UTC ISO-8601 with a trailing ``Z``.
        fill_ref: The fill's opaque reference, sent in ``fill_form`` (story 9.6); the
            companion reports the handed-over window under it. ``None`` when the driver was
            not called, and for outcomes stored before story 9.6.
    """

    application_id: UUID
    package_version: int = Field(ge=1)
    status: DriverStatus | None = None
    filled: tuple[FilledControl, ...] = Field(default=(), max_length=MAX_ENTRIES)
    declined: tuple[DeclinedControl, ...] = Field(default=(), max_length=MAX_ENTRIES)
    skipped: tuple[SkippedField, ...] = ()
    not_attempted: tuple[PlannedField, ...] = Field(default=(), max_length=MAX_ENTRIES)
    submit_controls: tuple[SubmitControl, ...] = ()
    submit_controls_truncated: bool = False
    page_actions: tuple[PageAction, ...] = ()
    notice: str | None = None
    wall_markers: tuple[WallMarker, ...] = ()
    refused_as: str | None = Field(default=None, max_length=MAX_URL_LENGTH)
    remedy_code: RemedyCode | None = None
    handed_over: bool = False
    at: str = Field(pattern=OBSERVED_AT_FORMAT.pattern)
    fill_ref: FillRef | None = None

    @model_validator(mode="before")
    @classmethod
    def _without_derived(cls, data: Any) -> Any:  # noqa: ANN401 - pydantic's raw input
        """A dumped outcome loads again: its derived fields are recomputed, never read."""
        if isinstance(data, dict) and DERIVED_FIELDS & data.keys():
            return {key: value for key, value in data.items() if key not in DERIVED_FIELDS}
        return data

    @computed_field  # type: ignore[prop-decorator]
    @property
    def banner(self) -> FallbackBanner | None:
        """How the Brief renders a status other than ``ok``; ``None`` for ``ok`` or no driver."""
        return outcome_banner(self.status, typed_known=bool(self.filled))

    @computed_field  # type: ignore[prop-decorator]
    @property
    def empty_count(self) -> int:
        """The fields left empty: declined, skipped and not attempted together."""
        return len(self.declined) + len(self.skipped) + len(self.not_attempted)

    @model_validator(mode="after")
    def _each_field_once(self) -> "PrefillOutcome":
        """A field is reported once; a window is handed over only after an ``ok`` fill."""
        references = [
            *(item.reference for item in self.filled),
            *(item.reference for item in self.declined),
            *(item.reference for item in self.not_attempted),
            *(item.reference for item in self.skipped if item.reference is not None),
        ]
        if len(references) != len(set(references)):
            raise ValueError("a field is filled, declined, skipped or not attempted, once")
        if self.handed_over and self.status is not DriverStatus.OK:
            raise ValueError("a window is handed over only after an ok fill")
        if self.status is None and (self.filled or self.declined or self.not_attempted):
            raise ValueError("an outcome without the driver has nothing filled or declined")
        return self


def outcome_banner(status: DriverStatus | None, *, typed_known: bool) -> FallbackBanner | None:
    """The banner of a pre-fill that ended ``status``.

    A ``failed`` fill that reported nothing typed says nothing of what the window holds: pressing
    again could type into a form already filled, so it loses its retry.
    """
    banner = banner_of(status)
    if banner is not None and status is DriverStatus.FAILED and not typed_known:
        return banner.model_copy(update={"retry": False})
    return banner


def needs_site_check(latest: PrefillOutcome | None, *, acknowledged: bool) -> bool:
    """Whether the latest pre-fill ended ``page_acted`` and Bruno has not said he checked."""
    return latest is not None and latest.status is DriverStatus.PAGE_ACTED and not acknowledged


def prefill_readiness(
    *,
    submitted: bool,
    readable: bool,
    generating: bool,
    adapted: bool,
    site_check: bool = False,
) -> PrefillReadiness:
    """Whether a pre-fill may run, in the order the Brief names what to do first.

    A submitted Application comes first: marking it sent also ends a pending site check. The
    form need not have been read: the press reads it first (story 9.5).

    Args:
        submitted: The Application was marked submitted, or has moved past it.
        site_check: The latest pre-fill ended ``page_acted`` and was not acknowledged.
        readable: The apply URL leads to an allowlisted form (6.4's ``form_readability``).
        generating: A generation job of the Offer is queued or running.
        adapted: A current passed adaptation is stored: a package can be frozen.
    """
    if submitted:
        return PrefillReadiness.ALREADY_SUBMITTED
    if site_check:
        return PrefillReadiness.CHECK_EMPLOYER_SITE
    if not readable:
        return PrefillReadiness.FORM_NOT_READABLE
    if generating:
        return PrefillReadiness.GENERATION_RUNNING
    if not adapted:
        return PrefillReadiness.NOT_ADAPTED
    return PrefillReadiness.READY


def is_submitted(status: ApplicationStatus) -> bool:
    """Whether an Application in ``status`` was marked submitted, or has moved past it."""
    return status not in BEFORE_SUBMISSION


def same_label(control_label: str, field_label: str) -> bool:
    """Whether ``field_label`` is the cleaned ``control_label``, 6.4's `` (N)`` suffix aside."""
    clean = clean_label(control_label)
    if not clean:
        return False
    if field_label == clean:
        return True
    suffix = _SUFFIXED.search(field_label)
    if suffix is None:
        return False
    base = field_label[: suffix.start()]
    return bool(base) and base == clean[: MAX_LABEL_LENGTH - len(suffix.group())]


def compatible(
    control: ControlKind,
    field: FieldKind,
    *,
    slot: ValueSlot | None = None,
    widget: WidgetRole | None = None,
) -> bool:
    """Whether a value of a ``field`` field (with its ``slot``) may go into a ``control``.

    An identity into a text input; a link into a URL or text input; an email into an email or
    text input, a phone into a tel, text or number input, another contact into a text input; an
    open question into a text input, a text area or a custom textbox; the CV into a file input.
    A choice or a fact goes nowhere: the snapshot holds no value for it.
    """
    if field is FieldKind.CONTACT:
        allowed = _CONTROLS_BY_SLOT.get(slot, _CONTACT_CONTROLS) if slot else _CONTACT_CONTROLS
        return control in allowed
    if field is FieldKind.OPEN_QUESTION and control is ControlKind.CUSTOM:
        return widget in TEXT_WIDGETS
    return control in _CONTROLS_BY_FIELD.get(field, frozenset())


def parses(control: ControlKind, value: str) -> bool:
    """Whether ``value`` is what a number or date control takes; any value for other controls."""
    if control is ControlKind.NUMBER:
        return _NUMBER.match(value.strip()) is not None
    if control is ControlKind.DATE:
        try:
            date.fromisoformat(value.strip())
        except ValueError:
            return False
    return True


def _accept_tokens(accept: str | None) -> set[str]:
    return {token.strip().lower() for token in (accept or "").split(",") if token.strip()}


def accepted_format(accept: str | None) -> CvFormat | None:
    """The CV format a file input with ``accept`` takes: the ``.docx`` first, else the ``.pdf``.

    No ``accept`` admits any file.
    """
    tokens = _accept_tokens(accept)
    if not tokens or tokens & DOCX_TYPES:
        return CvFormat.DOCX
    return CvFormat.PDF if tokens & PDF_TYPES else None


def _multiline(control: ObservedControl) -> bool:
    return control.kind in MULTILINE_CONTROLS or (
        control.kind is ControlKind.CUSTOM and control.widget is WidgetRole.EDITABLE
    )


def _over_budget(field: ExpectedField, control: ObservedControl, value: str) -> bool:
    if control.maxlength is not None:
        limit: int | None = control.maxlength
    else:
        limit = field.char_budget if field.budget_observed else None
    return len(value) > MAX_VALUE_LENGTH or (limit is not None and len(value) > limit)


def _skip(field: ExpectedField, reason: PlanSkip) -> SkippedField:
    return SkippedField(
        label=field.label[:MAX_LABEL_LENGTH], reference=field.reference or None, reason=reason
    )


def _distinct(skips: list[SkippedField]) -> tuple[SkippedField, ...]:
    """``skips`` with each label without a reference made distinct, 6.4's way (`` (2)``).

    Two fields may share a label once cut at the cap; a suffix keeps each one reported once.
    """
    seen: set[str] = set()
    distinct: list[SkippedField] = []
    for skip in skips:
        label = skip.label
        number = 2
        while skip.reference is None and label in seen:
            suffix = DUPLICATE_SUFFIX.format(number=number)
            label = skip.label[: MAX_LABEL_LENGTH - len(suffix)] + suffix
            number += 1
        if skip.reference is None:
            seen.add(label)
        distinct.append(skip if label == skip.label else skip.model_copy(update={"label": label}))
    return tuple(distinct)


def _mapped(
    field: ExpectedField, controls: Mapping[str, ObservedControl]
) -> ObservedControl | None:
    """The stored control ``field`` maps to, exactly by reference, label and kind; else ``None``."""
    control = controls.get(field.reference) if field.reference else None
    if control is None or not same_label(control.label, field.label):
        return None
    kind_ok = compatible(control.kind, field.kind, slot=field.slot, widget=control.widget)
    return control if kind_ok else None


def _file_entry(
    snapshot: "PackageSnapshot", control: ObservedControl, intact: Collection[CvFormat]
) -> FillEntry | PlanSkip:
    """The upload of the version's file the control accepts, when it is still the one frozen."""
    chosen = accepted_format(control.accept)
    if chosen is None:
        return PlanSkip.FILE_TYPE_NOT_ACCEPTED
    if chosen not in intact:
        return PlanSkip.FILE_CHANGED
    path = snapshot.docx_host_path if chosen is CvFormat.DOCX else snapshot.pdf_host_path
    if not path.strip():
        return PlanSkip.NO_VALUE
    return FillEntry(
        reference=control.reference, label=control.label, kind=control.kind, value=path
    )


def _text_entry(field: ExpectedField, control: ObservedControl) -> FillEntry | PlanSkip:
    value = field.value
    if not _multiline(control) and _LINE_BREAK.search(value):
        return PlanSkip.MULTILINE_VALUE
    if not parses(control.kind, value):
        return PlanSkip.KIND_MISMATCH
    if _over_budget(field, control, value):
        return PlanSkip.OVER_BUDGET
    return FillEntry(
        reference=control.reference, label=control.label, kind=control.kind, value=value
    )


def _entry(
    snapshot: "PackageSnapshot",
    field: ExpectedField,
    controls: Mapping[str, ObservedControl],
    intact: Collection[CvFormat],
) -> FillEntry | PlanSkip:
    """The entry for ``field``, or why it is left out, the checks in a fixed order."""
    if field.uncertain:
        return PlanSkip.UNLABELLED
    if field.kind is FieldKind.FILE:
        if not is_cv_file(field):
            return PlanSkip.NOT_A_CV_FILE
        control = _mapped(field, controls)
        return PlanSkip.NOT_MAPPED if control is None else _file_entry(snapshot, control, intact)
    has_value = field.kind in _CONTROLS_BY_FIELD or field.kind is FieldKind.CONTACT
    if not has_value or not field.value.strip():
        return PlanSkip.NO_VALUE
    control = _mapped(field, controls)
    return PlanSkip.NOT_MAPPED if control is None else _text_entry(field, control)


def plan_from_snapshot(
    snapshot: "PackageSnapshot",
    controls: ObservedForm,
    apply_url: str,
    *,
    intact: Collection[CvFormat],
) -> PrefillPlan:
    """The fill plan of ``snapshot``, on the controls of the read that produced its list.

    Args:
        snapshot: The frozen package: its field list's values, and its two files' host paths.
        controls: The stored controls of the read the snapshot's observed list came from.
        apply_url: The form's URL.
        intact: The version's files whose hash on disk is still the snapshot's.

    Returns:
        The plan, in the field list's order, and every field left out with its reason.
    """
    fields = snapshot.field_list.fields
    if snapshot.field_list.source is not Confidence.OBSERVED:
        skipped = _distinct([_skip(field, PlanSkip.NOT_OBSERVED) for field in fields])
        return PrefillPlan(FillPlan(url=apply_url), skipped)
    by_reference = {control.reference: control for control in controls.controls}
    entries: list[FillEntry] = []
    skips: list[SkippedField] = []
    for field in fields:
        found = _entry(snapshot, field, by_reference, intact)
        if isinstance(found, PlanSkip):
            skips.append(_skip(field, found))
        elif len(entries) >= MAX_ENTRIES:
            skips.append(_skip(field, PlanSkip.PLAN_FULL))
        else:
            entries.append(found)
    return PrefillPlan(FillPlan(url=apply_url, entries=tuple(entries)), _distinct(skips))


def outcome_of(
    application_id: UUID,
    package_version: int,
    planned: PrefillPlan,
    result: FillResult | None,
    at: str,
    fill_ref: str | None = None,
) -> PrefillOutcome:
    """The outcome of ``planned``: the driver's ``result`` (``None`` when not called).

    ``fill_ref`` is the reference the plan was sent with (story 9.6); kept only when the
    driver was called.

    A planned entry the driver neither set nor declined (it stopped first) is ``not_attempted``.
    The outcome is total over ``planned`` (:func:`assert_total`): every planned entry and every
    skip appears exactly once.

    Raises:
        ValueError: The outcome would not be total over the plan (a bug, never a driver result).
    """
    if result is None:
        outcome = PrefillOutcome(
            application_id=application_id,
            package_version=package_version,
            skipped=planned.skipped,
            at=at,
        )
        assert_total(outcome, planned)
        return outcome
    planned_refs = {entry.reference for entry in planned.plan.entries}
    filled = tuple(item for item in result.filled if item.reference in planned_refs)
    set_refs = {item.reference for item in filled}
    declined = tuple(
        item
        for item in result.declined
        if item.reference in planned_refs and item.reference not in set_refs
    )
    reached = set_refs | {item.reference for item in declined}
    not_attempted = tuple(
        PlannedField(label=entry.label, reference=entry.reference)
        for entry in planned.plan.entries
        if entry.reference not in reached
    )
    outcome = PrefillOutcome(
        application_id=application_id,
        package_version=package_version,
        status=result.status,
        filled=filled,
        declined=declined,
        skipped=planned.skipped,
        not_attempted=not_attempted,
        submit_controls=result.submit_controls,
        submit_controls_truncated=result.submit_controls_truncated,
        page_actions=result.page_actions,
        notice=result.notice,
        wall_markers=result.wall_markers,
        refused_as=result.refused_as,
        remedy_code=remedy_code_of(result.remedy),
        handed_over=result.status is DriverStatus.OK,
        at=at,
        fill_ref=fill_ref,
    )
    assert_total(outcome, planned)
    return outcome


def assert_total(outcome: PrefillOutcome, planned: PrefillPlan) -> None:
    """Every field of ``planned`` appears exactly once in ``outcome``.

    Each planned entry is filled, declined or not attempted, once; the skips are the plan's own,
    and a skip without a reference is named by a label no other such skip has. Outcomes stored
    before story 6.6 are never checked here: only a new outcome is.

    Raises:
        ValueError: A planned field is missing, repeated, or reported but never planned.
    """
    reported = [
        *(item.reference for item in outcome.filled),
        *(item.reference for item in outcome.declined),
        *(item.reference for item in outcome.not_attempted),
    ]
    planned_refs = [entry.reference for entry in planned.plan.entries]
    if sorted(reported) != sorted(planned_refs):
        raise ValueError("every planned entry is filled, declined or not attempted, once")
    if outcome.skipped != planned.skipped:
        raise ValueError("the outcome's skips are the plan's own")
    unreferenced = [item.label for item in outcome.skipped if item.reference is None]
    if len(unreferenced) != len(set(unreferenced)):
        raise ValueError("a field without a reference is skipped once, by its label")
