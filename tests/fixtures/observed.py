"""Story 6.4's doubles: the observed lists in memory, and a form driver that records its calls."""

from dataclasses import dataclass, field
from uuid import UUID

from propulse.domain.ats import AtsTarget
from propulse.domain.driver import (
    ControlKind,
    DeclinedControl,
    DeclineReason,
    DriverStatus,
    FilledControl,
    FilledKind,
    FillPlan,
    FillResult,
    FormRequest,
    ObservedControl,
    ObservedForm,
    SubmitControl,
    SubmitKind,
    request_host,
)
from propulse.domain.form_keys import FormKey
from propulse.domain.observed_fields import stored_form
from propulse.ports.errors import StoreError

LEVER_APPLY = "https://jobs.lever.co/example/5a1b-22c3/apply"
LEVER_SAME_FORM = "https://jobs.lever.co/example/5a1b-22c3?lever-source=mail"
REAL_QUESTION = "Describe a GenAI system you took to production"
REAL_SHORT_QUESTION = "Why this team?"
SALARY = "Salary expectation"


@dataclass(frozen=True)
class StoredRead:
    """One stored observed list."""

    key: FormKey
    offer_id: UUID
    target: AtsTarget
    form: ObservedForm


@dataclass
class MemoryObservedForms:
    """An in-memory :class:`ObservedFormRepository`; ``fail`` makes every read raise."""

    rows: list[StoredRead] = field(default_factory=list)
    fail: bool = False
    fail_add: bool = False

    def add(self, key: FormKey, *, offer_id: UUID, target: AtsTarget, form: ObservedForm) -> None:
        if self.fail_add:
            raise StoreError("the store failed to write an observed field list")
        self.rows.append(StoredRead(key, offer_id, target, stored_form(form)))

    def history(self, key: FormKey) -> tuple[AtsTarget, ...]:
        if self.fail:
            raise StoreError("the store failed to read the observed field lists")
        return tuple(row.target for row in self.rows if row.key == key)

    def latest(self, key: FormKey) -> AtsTarget | None:
        found = self.history(key)
        return found[-1] if found else None

    def form_of(self, key: FormKey, observed_at: str) -> ObservedForm | None:
        if self.fail:
            raise StoreError("the store failed to read the observed field lists")
        found = [
            row.form
            for row in self.rows
            if row.key == key and row.target.observed_at == observed_at
        ]
        return found[-1] if found else None


def observed_form(
    *,
    status: DriverStatus = DriverStatus.OK,
    truncated: bool = False,
    controls: tuple[ObservedControl, ...] | None = None,
    host: str = "jobs.lever.co",
) -> ObservedForm:
    """A read of a Lever-like form: identity, contact, two custom questions and a salary."""
    if controls is None:
        controls = (
            ObservedControl(reference="input|id|name", label="Full name", kind=ControlKind.TEXT),
            ObservedControl(reference="input|id|email", label="Email", kind=ControlKind.EMAIL),
            ObservedControl(
                reference="textarea|id|q1",
                label=f"{REAL_QUESTION} *",
                kind=ControlKind.TEXTAREA,
                required=True,
                maxlength=1000,
            ),
            ObservedControl(
                reference="input|id|q2", label=REAL_SHORT_QUESTION, kind=ControlKind.TEXT
            ),
            ObservedControl(reference="input|id|salary", label=SALARY, kind=ControlKind.TEXT),
            ObservedControl(
                reference="select|id|country", label="Country", kind=ControlKind.SELECT
            ),
        )
    if status is not DriverStatus.OK:
        refused_as = "linkedin.com" if status is DriverStatus.JOB_BOARD_REFUSED else None
        return ObservedForm(host=host, status=status, refused_as=refused_as)
    return ObservedForm(host=host, status=status, controls=controls, controls_truncated=truncated)


@dataclass
class RecordingDriver:
    """A :class:`FormDriverPort` that answers ``form`` and records every request.

    A fill answers ``failed`` by default; ``fill_status`` names another status, and with ``ok``
    every entry is reported set (a file by its name), except the references in ``decline``.
    """

    form: ObservedForm = field(default_factory=observed_form)
    reads: list[FormRequest] = field(default_factory=list)
    fills: list[FillPlan] = field(default_factory=list)
    fill_status: DriverStatus = DriverStatus.FAILED
    decline: frozenset[str] = frozenset()

    def read_form(self, request: FormRequest) -> ObservedForm:
        self.reads.append(request)
        return self.form

    def fill_form(self, plan: FillPlan) -> FillResult:
        self.fills.append(plan)
        host = request_host(plan.url)
        if self.fill_status is not DriverStatus.OK:
            refused = "linkedin.com" if self.fill_status is DriverStatus.JOB_BOARD_REFUSED else None
            return FillResult(host=host, status=self.fill_status, refused_as=refused)
        filled = tuple(
            FilledControl(
                reference=entry.reference,
                label=entry.label,
                kind=FilledKind.FILE if entry.kind is ControlKind.FILE else FilledKind.TEXT,
                file_name=entry.value.replace("\\", "/").rsplit("/", 1)[-1]
                if entry.kind is ControlKind.FILE
                else None,
            )
            for entry in plan.entries
            if entry.reference not in self.decline
        )
        declined = tuple(
            DeclinedControl(
                reference=entry.reference, label=entry.label, reason=DeclineReason.CONTROL_CHANGED
            )
            for entry in plan.entries
            if entry.reference in self.decline
        )
        submits = (SubmitControl(label="Submit application", kind=SubmitKind.BUTTON),)
        return FillResult(
            host=host,
            status=DriverStatus.OK,
            filled=filled,
            declined=declined,
            submit_controls=submits,
        )
