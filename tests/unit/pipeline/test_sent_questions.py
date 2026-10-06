"""Story 9.6's service: it reads the question and records what happened to it; it never marks.

The stores and the companion's status are in-memory doubles. The last tests pin that no closing,
re-read, timer, page event or companion stop can reach the mark: the service, the companion's
memory and the question's routes hold no transition and call no mark.
"""

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from uuid import UUID, uuid4

import pytest

from propulse import observability
from propulse.domain.applications import Application, ApplicationStatus
from propulse.domain.driver import (
    PROTOCOL_VERSION,
    CompanionStatus,
    DriverStatus,
    HandedOverWindow,
    WindowState,
)
from propulse.domain.offers import Offer
from propulse.domain.prefill import PrefillOutcome
from propulse.domain.sent_question import SentEvent, SentRecord, handed_over
from propulse.pipeline.sent_question import (
    SENT_QUESTION_EVENT,
    STATE_FAILED_EVENT,
    SentQuestions,
)
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.fixtures.scoring import offer

REPO: Final = Path(__file__).resolve().parents[3]
REF: Final = "c0ffee42"
AT: Final = "2026-10-06T09:00:00.000Z"
NOW: Final = datetime(2026, 10, 6, 9, 30, tzinfo=UTC)
rig_versions: list[int | None] = [3]
"""The Offer's latest frozen version, as the rig's service reads it."""


@dataclass
class Store:
    outcomes: list[PrefillOutcome] = field(default_factory=list)
    records: list[tuple[UUID, int, SentRecord]] = field(default_factory=list)
    acknowledged_: bool = False
    fail: bool = False

    def latest_handed_over(self, application_id: UUID) -> PrefillOutcome | None:
        if self.fail:
            raise StoreUnavailable("unread")
        found = [item for item in self.outcomes if handed_over(item)]
        return found[-1] if found else None

    def sent_records(self, application_id: UUID, fill_ref: str) -> tuple[SentRecord, ...]:
        return tuple(record for _, _, record in self.records if record.fill_ref == fill_ref)

    def record_sent(
        self, application_id: UUID, *, offer_id: UUID, package_version: int, record: SentRecord
    ) -> None:
        self.records.append((application_id, package_version, record))


class Prefills:
    def __init__(self, store: Store) -> None:
        self.store = store

    def latest(self, application_id: UUID) -> PrefillOutcome | None:
        return self.store.outcomes[-1] if self.store.outcomes else None

    def acknowledged(self, application_id: UUID) -> bool:
        return self.store.acknowledged_


class Status:
    def __init__(self, answer: CompanionStatus | None) -> None:
        self.answer = answer
        self.reads = 0

    def report(self) -> CompanionStatus | None:
        self.reads += 1
        return self.answer


@dataclass
class Rig:
    offer: Offer
    application: Application
    store: Store
    status: Status
    service: SentQuestions


def _offer() -> Offer:
    return offer(7)


def _outcome(
    application: Application,
    status: DriverStatus | None = DriverStatus.OK,
    ref: str | None = REF,
) -> PrefillOutcome:
    return PrefillOutcome(
        application_id=application.id,
        package_version=3,
        status=status,
        handed_over=status is DriverStatus.OK,
        at=AT,
        fill_ref=ref,
    )


def _window(state: WindowState) -> CompanionStatus:
    window = HandedOverWindow(fill_ref=REF, state=state)
    return CompanionStatus(protocol=PROTOCOL_VERSION, handed_over=(window,))


def _closed() -> CompanionStatus:
    return _window(WindowState.CLOSED)


@pytest.fixture
def rig() -> Rig:
    offer = _offer()
    application = Application.model_validate(
        {
            "id": str(uuid4()),
            "offer_id": str(offer.id),
            "status": "identified",
            "created_at": AT,
        }
    )
    store = Store(outcomes=[_outcome(application)])
    status = Status(_closed())

    def find(ref: UUID | int) -> Offer:
        return offer

    rig_versions.clear()
    rig_versions.append(3)

    service = SentQuestions(
        find,
        lambda offer_id: application,
        Prefills(store),  # type: ignore[arg-type]
        store,  # type: ignore[arg-type]
        status,
        latest_version=lambda offer_id: rig_versions[-1],
        clock=lambda: NOW,
    )
    return Rig(offer, application, store, status, service)


@pytest.fixture
def sink() -> Iterator[RecordingSink]:
    recording = RecordingSink()
    observability.configure(recording)
    yield recording
    observability.configure(None)


def test_a_closed_window_asks_and_a_showing_is_recorded_and_audited(
    rig: Rig, sink: RecordingSink
) -> None:
    asked = rig.service.ask(7)
    recorded = rig.service.record(7, REF, SentEvent.SHOWN)

    assert asked is not None and asked.window is WindowState.CLOSED and asked.package_version == 3
    assert recorded is True
    [(application_id, version, record)] = rig.store.records
    assert (application_id, version) == (rig.application.id, 3)
    assert record == SentRecord(fill_ref=REF, event=SentEvent.SHOWN, at="2026-10-06T09:30:00.000Z")
    [entry] = sink.by_event(SENT_QUESTION_EVENT)
    assert entry.actor == "system" and entry.status == "shown"  # the Brief showed it
    assert entry.payload == {"version": 3, "event": "shown", "shown": 0}


def test_another_fill_a_dismissed_one_or_a_third_showing_is_not_recorded(rig: Rig) -> None:
    assert rig.service.record(7, "another", SentEvent.SHOWN) is False
    assert rig.service.record(7, REF, SentEvent.SHOWN) is True
    assert rig.service.record(7, REF, SentEvent.SHOWN) is True
    assert rig.service.record(7, REF, SentEvent.SHOWN) is False
    assert rig.service.record(7, REF, SentEvent.NOT_YET) is True
    assert rig.service.record(7, REF, SentEvent.NOT_YET) is False
    assert rig.service.ask(7) is None


def test_a_marked_application_is_asked_nothing_and_records_nothing(rig: Rig) -> None:
    marked = rig.application.model_copy(update={"status": ApplicationStatus.SUBMITTED_MANUALLY})
    rig.service._application = lambda offer_id: marked

    assert rig.service.ask(7) is None
    assert rig.service.record(7, REF, SentEvent.SHOWN) is False
    assert rig.status.reads == 0


def test_an_unread_store_asks_nothing_and_records_the_type(rig: Rig, sink: RecordingSink) -> None:
    rig.store.fail = True

    assert rig.service.question(rig.offer) is None
    [entry] = sink.by_event(STATE_FAILED_EVENT)
    assert entry.payload == {"error_type": "StoreUnavailable"}


def test_the_companion_is_asked_only_before_the_first_showing(rig: Rig) -> None:
    rig.service.ask(7)
    rig.service.record(7, REF, SentEvent.SHOWN)
    reads = rig.status.reads
    again = rig.service.ask(7)

    assert reads == 2 and rig.status.reads == 2  # the ask, then the showing's check; no more
    assert again is not None and again.again is True


@pytest.mark.parametrize("answer", [_window(WindowState.OPEN), None, CompanionStatus()])
def test_a_showing_is_refused_while_the_window_is_open_or_unknown(
    rig: Rig, answer: CompanionStatus | None
) -> None:
    rig.status.answer = answer

    assert rig.service.record(7, REF, SentEvent.SHOWN) is False
    assert rig.store.records == []
    assert rig.service.record(7, REF, SentEvent.NOT_YET) is True  # an answer is always kept


def test_pas_encore_is_by_the_user(rig: Rig, sink: RecordingSink) -> None:
    rig.service.record(7, REF, SentEvent.NOT_YET)

    [entry] = sink.by_event(SENT_QUESTION_EVENT)
    assert (entry.actor, entry.status) == ("bruno", "not_yet")


@pytest.mark.parametrize(
    "later", [DriverStatus.DRIVER_BUSY, DriverStatus.DEADLINE, DriverStatus.FAILED, None]
)
def test_a_later_press_that_handed_nothing_over_does_not_erase_the_question(
    rig: Rig, later: DriverStatus | None
) -> None:
    rig.store.outcomes.append(_outcome(rig.application, later, ref=None))

    asked = rig.service.ask(7)

    assert asked is not None and asked.fill_ref == REF
    assert rig.service.record(7, REF, SentEvent.SHOWN) is True


def test_a_newer_frozen_version_makes_the_question_stale(rig: Rig) -> None:
    rig_versions.append(4)

    asked = rig.service.ask(7)

    assert asked is not None and asked.stale is True and asked.package_version == 3


def test_after_page_acted_the_site_check_is_named(rig: Rig) -> None:
    rig.store.outcomes = [_outcome(rig.application, DriverStatus.PAGE_ACTED)]
    pending = rig.service.ask(7)
    rig.store.acknowledged_ = True
    checked = rig.service.ask(7)

    assert pending is not None and pending.page_acted is True and pending.site_checked is False
    assert checked is not None and checked.site_checked is True


# ------------------------------------------------------------------- nothing else ever marks

MARK_NAMES: Final = frozenset(
    {"mark", "mark_submitted", "Submission", "ApplicationTransitionRepository", "transitions"}
)
NEVER_MARKING: Final = (
    "propulse/pipeline/sent_question.py",
    "propulse/api/sent_question.py",
    "propulse/domain/sent_question.py",
    "companion/driver/_handovers.py",
    "companion/driver/_driver.py",
    "companion/protocol.py",
)


@pytest.mark.parametrize("path", NEVER_MARKING)
def test_no_closing_timer_event_or_stop_path_can_reach_the_mark(path: str) -> None:
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    names = {
        node.attr if isinstance(node, ast.Attribute) else node.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute | ast.Name)
    }
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom | ast.Import)
        for alias in node.names
    }

    assert names & MARK_NAMES == set()
    assert imported & MARK_NAMES == set()


def test_the_service_is_wired_with_no_transition_repository() -> None:
    import inspect  # noqa: PLC0415

    parameters = list(inspect.signature(SentQuestions).parameters)

    assert parameters == [
        "find",
        "application",
        "prefills",
        "records",
        "status",
        "latest_version",
        "clock",
    ]


def test_a_long_unknown_window_is_asked_presumed_closed_and_never_recorded_shown(rig: Rig) -> None:
    rig.status.answer = None  # unreadable: keep waiting...
    waiting = rig.service.ask(7)
    rig.service._clock = lambda: datetime(2026, 10, 6, 10, 0, 1, tzinfo=UTC)  # ...past the budget
    presumed = rig.service.ask(7)

    assert waiting is not None and waiting.window is WindowState.UNKNOWN
    assert presumed is not None and presumed.window is WindowState.CLOSED and presumed.presumed
    assert rig.service.record(7, REF, SentEvent.SHOWN) is False
    assert rig.store.records == []
