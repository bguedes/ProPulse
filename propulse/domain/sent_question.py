"""``Tu l'as envoyée ?`` when the pre-filled window closes (story 9.6): its pure rules.

A fill that handed its window over (it ended ``ok``, or ``page_acted``, where the window is
handed over too) carries an opaque ``fill_ref``, which the container minted and sent in
``fill_form``. The question is always about the Application's latest such fill: a later press
that handed nothing over (``driver_busy``, ``deadline``, ``failed``...) does not erase it.

The companion's ``status`` reports that window, open or closed, from memory
(:class:`~propulse.domain.driver.CompanionStatus`). :func:`window_state` reads it:

- a running companion of protocol 2 or later that lists the fill says ``open`` or ``closed``;
- one that answers and does not list it has restarted since (its stop closed every window, or
  it forgot the oldest): ``closed``;
- a companion that cannot be read (no URL or token, a timeout, a refusal, a bad envelope) or
  that is too old to report windows: ``unknown``, which means keep waiting, never closed.

When a window stays ``unknown`` longer than :data:`PRESUME_CLOSED_AFTER` after its fill (the
Brief's polling budget), its closing is presumed and the Brief asks; a presumed question is
never recorded as shown, so it is asked on each opening until it is answered or the companion
can be read again.

Once the window is closed, the Brief asks ``Tu l'as envoyée ? [Oui] [Pas encore]``:

- ``Oui`` is Bruno's explicit mark: the app calls the existing mark route (story 3.11) with the
  version that fill typed, and, after ``page_acted``, the 6.6 acknowledgement first;
- when a newer package version was frozen since that fill (``stale``), the mark route would
  refuse it, so the Brief says so and only offers ``Compris`` (recorded as ``Pas encore``);
- ``Pas encore`` dismisses the question for that fill (:attr:`SentEvent.NOT_YET`, appended);
- a question shown and not answered comes back once, on the next opening of that Brief (with
  ``again`` set): each showing is appended (:attr:`SentEvent.SHOWN`), and after
  :data:`MAX_SHOWINGS` it is not asked again for that fill.

:func:`sent_question` is the server's one rule (AD-17). It never marks anything: a closed
window, a timer, a page event or the companion's stop only make the question visible.
"""

from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from enum import StrEnum, unique
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.ats import OBSERVED_AT_FORMAT
from propulse.domain.driver import CompanionStatus, DriverStatus, FillRef, WindowState
from propulse.domain.prefill import PrefillOutcome

HANDED_OVER_STATUSES: Final = frozenset({DriverStatus.OK, DriverStatus.PAGE_ACTED})
"""The fill statuses after which the driver leaves the window with Bruno."""
MAX_SHOWINGS: Final = 2
"""When the window closed (or on the first opening after), then once more on the next opening."""
PRESUME_CLOSED_AFTER: Final = timedelta(hours=1)
"""How long a window may stay unknown before its closing is presumed: the Brief's polling
budget (``SENT_POLL_LIMIT`` x ``SENT_POLL_MS`` in ``frontend/src/api/sentQuestion.ts``)."""


@unique
class SentEvent(StrEnum):
    """What was recorded about a fill's question, append-only."""

    SHOWN = "shown"
    """The Brief showed the question (once per opening), the window known closed."""
    NOT_YET = "not_yet"
    """Bruno answered ``Pas encore`` (or ``Compris``): the question is dismissed for that fill."""


class SentRecord(BaseModel):
    """One thing recorded about the question of the fill ``fill_ref``.

    Attributes:
        fill_ref: The fill's opaque reference.
        event: Shown, or dismissed with ``Pas encore``.
        at: When; UTC ISO-8601 with a trailing ``Z``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fill_ref: FillRef
    event: SentEvent
    at: str = Field(pattern=OBSERVED_AT_FORMAT.pattern)


class SentQuestion(BaseModel):
    """The question about the latest handed-over fill, as the Brief renders it.

    Attributes:
        fill_ref: The fill's opaque reference; the answer names it.
        package_version: The frozen version that fill typed: ``Oui`` marks this one.
        page_acted: The fill ended ``page_acted``: the question has its own wording, and
            ``Oui`` also records the 6.6 acknowledgement.
        site_checked: After ``page_acted``, Bruno already said he checked the employer's site:
            ``Oui`` needs no acknowledgement then.
        window: ``open`` or ``unknown``: the Brief waits and asks again; ``closed``: it asks.
        again: The question was shown before and not answered: this is its last showing.
        presumed: The window stayed unknown past :data:`PRESUME_CLOSED_AFTER`: its closing is
            presumed; the showing is never recorded.
        stale: A newer package version was frozen since that fill: the mark route would refuse
            its version, so the Brief points to ``Mark as submitted`` and offers ``Compris``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    fill_ref: FillRef
    package_version: int = Field(ge=1)
    page_acted: bool = False
    site_checked: bool = False
    window: WindowState
    again: bool = False
    presumed: bool = False
    stale: bool = False


type WindowOf = Callable[[str], WindowState]


def window_state(report: CompanionStatus | None, fill_ref: str) -> WindowState:
    """The state of the window of ``fill_ref``, as the companion's ``status`` says.

    Unreadable, or too old to report windows: ``unknown``. Readable and not listing the fill:
    it restarted since, and its stop closed every window: ``closed``.
    """
    if report is None or not report.reports_windows:
        return WindowState.UNKNOWN
    window = report.window(fill_ref)
    return WindowState.CLOSED if window is None else window.state


def handed_over(outcome: PrefillOutcome | None) -> bool:
    """Whether ``outcome`` handed its window over, with a reference to ask about."""
    return (
        outcome is not None
        and outcome.fill_ref is not None
        and outcome.status in HANDED_OVER_STATUSES
    )


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def sent_question(  # noqa: PLR0913 - every input of the one rule, by name
    fill: PrefillOutcome | None,
    *,
    submitted: bool,
    records: Collection[SentRecord],
    window: WindowOf,
    now: datetime,
    latest_version: int | None = None,
    site_checked: bool = False,
) -> SentQuestion | None:
    """The question about ``fill``, or ``None`` when there is none to ask or wait for.

    Args:
        fill: The Application's latest fill that handed its window over.
        submitted: The Application is marked submitted, or moved past it.
        records: What was recorded about its fills' questions.
        window: The state of a fill's window; asked only before the question was first shown
            (a question shown implies a closed window).
        now: The current UTC time, to presume a long-unknown window closed.
        latest_version: The Offer's latest frozen package version, when known.
        site_checked: Bruno already acknowledged the site check after that fill.

    Raises:
        ValueError: The fill's time is not an ISO time.
    """
    if submitted or fill is None or not handed_over(fill) or fill.fill_ref is None:
        return None
    mine = [record for record in records if record.fill_ref == fill.fill_ref]
    if any(record.event is SentEvent.NOT_YET for record in mine):
        return None
    shown = sum(1 for record in mine if record.event is SentEvent.SHOWN)
    if shown >= MAX_SHOWINGS:
        return None
    state = WindowState.CLOSED if shown else window(fill.fill_ref)
    presumed = state is WindowState.UNKNOWN and now - _at(fill.at) > PRESUME_CLOSED_AFTER
    page_acted = fill.status is DriverStatus.PAGE_ACTED
    return SentQuestion(
        fill_ref=fill.fill_ref,
        package_version=fill.package_version,
        page_acted=page_acted,
        site_checked=page_acted and site_checked,
        window=WindowState.CLOSED if presumed else state,
        again=shown > 0,
        presumed=presumed,
        stale=latest_version is not None and latest_version != fill.package_version,
    )
