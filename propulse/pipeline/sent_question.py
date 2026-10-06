"""``Tu l'as envoyée ?`` (story 9.6): the question about the latest handed-over fill, its records.

:class:`SentQuestions` reads the question the Brief asks once a handed-over window closed
(:func:`~propulse.domain.sent_question.sent_question`, the server's one rule) and records what
happened to it, append-only: that the Brief showed it (actor ``system``), or Bruno's
``Pas encore`` (actor ``bruno``).

The question is about the Application's latest fill that handed its window over, whatever
happened after it. The companion's ``status`` is read only while that question could still come
and was never shown: once shown, the window is known closed. It is read on the Brief's read and on
the Brief's own bounded re-read while that window is open or unknown; never in a background loop.
A showing is recorded only when the window is known closed: never while it is open, unknown or
merely presumed closed.

Nothing here marks an Application. Bruno's ``Oui`` goes, from the Brief, through the existing
mark route (story 3.11) with the version that fill typed, and, after ``page_acted``, through the
6.6 acknowledgement first. A closed window, a timer, a page event or the companion's stop only
make the question visible.

Entry: ``application.sent_question`` (the event, the fill's version), with ids, statuses and
counts only.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final, Literal
from uuid import UUID

from propulse import observability
from propulse.domain.applications import Application
from propulse.domain.components import Component
from propulse.domain.driver import DriverStatus, WindowState
from propulse.domain.offers import Offer
from propulse.domain.prefill import PrefillOutcome, is_submitted
from propulse.domain.sent_question import (
    MAX_SHOWINGS,
    SentEvent,
    SentQuestion,
    SentRecord,
    sent_question,
    window_state,
)
from propulse.ports.handovers import HandoverStatusPort
from propulse.ports.prefills import PrefillRepository, SentRecordRepository

SENT_QUESTION_EVENT: Final = "application.sent_question"
STATE_FAILED_EVENT: Final = "offer.sent_question_failed"
ACTORS: Final[dict[SentEvent, Literal["system", "bruno"]]] = {
    SentEvent.SHOWN: "system",
    SentEvent.NOT_YET: "bruno",
}
"""Who each record is by: the Brief showing the question, or Bruno's answer."""

type Find = Callable[[UUID | int], Offer]
type ApplicationOf = Callable[[UUID], Application | None]
type Clock = Callable[[], datetime]
type LatestVersion = Callable[[UUID], int | None]


def _system_clock() -> datetime:
    return datetime.now(UTC)


class SentQuestions:
    """Reads the question about an Offer's latest handed-over fill and records what happened."""

    def __init__(  # noqa: PLR0913 - each source is a seam
        self,
        find: Find,
        application: ApplicationOf,
        prefills: PrefillRepository,
        records: SentRecordRepository,
        status: HandoverStatusPort,
        *,
        latest_version: LatestVersion | None = None,
        clock: Clock = _system_clock,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            application: The Offer's Application, or ``None``.
            prefills: The pre-fill outcomes and the site-check acknowledgements.
            records: The latest handed-over fill, and what was recorded about each question.
            status: The companion's ``status``: its handed-over windows.
            latest_version: The Offer's latest frozen package version, or ``None``; without
                it, no question is ever ``stale``.
            clock: The current UTC time, for each record's ``at`` and the presumed closing.
        """
        self._find = find
        self._application = application
        self._prefills = prefills
        self._records = records
        self._status = status
        self._latest_version = latest_version
        self._clock = clock

    def question(self, offer: Offer) -> SentQuestion | None:
        """The question about ``offer``'s latest handed-over fill; ``None`` without one.

        Never raises: anything unread answers ``None``, recorded by type; the question is never
        asked from a guess, and ``Mark as submitted`` stays where it was.
        """
        try:
            application = self._application(offer.id)
            fill = self._asked(application)
            if application is None or fill is None or fill.fill_ref is None:
                return None
            version = None if self._latest_version is None else self._latest_version(offer.id)
            return sent_question(
                fill,
                submitted=False,
                records=self._records.sent_records(application.id, fill.fill_ref),
                window=lambda ref: window_state(self._status.report(), ref),
                now=self._clock(),
                latest_version=version,
                site_checked=self._site_checked(application, fill),
            )
        except Exception as err:  # unread: no question; only the type is recorded
            observability.emit(
                STATE_FAILED_EVENT,
                component=Component.PACKAGE_ASSEMBLER,
                level="warning",
                offer_id=offer.id,
                status="failed",
                payload=observability.describe_error(err),
            )
            return None

    def ask(self, ref: UUID | int) -> SentQuestion | None:
        """The question about the Offer ``ref``'s latest handed-over fill (the Brief's re-read).

        Raises:
            OfferNotFound: No Offer matches ``ref``.
        """
        return self.question(self._find(ref))

    def record(self, ref: UUID | int, fill_ref: str, event: SentEvent) -> bool:
        """Record that the Brief showed the question about ``fill_ref``, or Bruno's ``Pas encore``.

        Only the question being asked is recorded: the latest handed-over fill's, unanswered. A
        showing is recorded only when its window is known closed (never while open, unknown or
        presumed closed), and not past :data:`~propulse.domain.sent_question.MAX_SHOWINGS`.
        Nothing is ever marked.

        Returns:
            Whether a record was appended.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            StoreError: The store could not be read or written.
        """
        offer = self._find(ref)
        application = self._application(offer.id)
        fill = self._asked(application)
        if application is None or fill is None or fill.fill_ref != fill_ref:
            return False
        records = self._records.sent_records(application.id, fill_ref)
        if any(item.event is SentEvent.NOT_YET for item in records):
            return False
        shown = sum(1 for item in records if item.event is SentEvent.SHOWN)
        if event is SentEvent.SHOWN and not self._may_show(fill_ref, shown):
            return False
        at = observability.format_timestamp(self._clock())
        record = SentRecord(fill_ref=fill_ref, event=event, at=at)
        self._records.record_sent(
            application.id,
            offer_id=offer.id,
            package_version=fill.package_version,
            record=record,
        )
        observability.emit(
            SENT_QUESTION_EVENT,
            component=Component.PACKAGE_ASSEMBLER,
            actor=ACTORS[event],
            offer_id=offer.id,
            status=event.value,
            payload={"version": fill.package_version, "event": event.value, "shown": shown},
        )
        return True

    def _may_show(self, fill_ref: str, shown: int) -> bool:
        """A showing is recorded under the cap, and the first only once the window is closed."""
        if shown >= MAX_SHOWINGS:
            return False
        if shown:
            return True  # shown before: the window was known closed then
        return window_state(self._status.report(), fill_ref) is WindowState.CLOSED

    def _site_checked(self, application: Application, fill: PrefillOutcome) -> bool:
        """After ``page_acted``: Bruno acknowledged it, or a later press needed him to."""
        if fill.status is not DriverStatus.PAGE_ACTED:
            return False
        latest = self._prefills.latest(application.id)
        if latest is None or latest.fill_ref != fill.fill_ref:
            return True  # a later press was admitted only after the acknowledgement
        return self._prefills.acknowledged(application.id)

    def _asked(self, application: Application | None) -> PrefillOutcome | None:
        """The latest fill that handed a window over, while nothing is marked."""
        if application is None or is_submitted(application.status):
            return None
        return self._records.latest_handed_over(application.id)
