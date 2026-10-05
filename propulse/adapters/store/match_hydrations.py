"""A match decision and the Offer's text it decides, written together (story 9.3).

:class:`StoreMatchHydrations` implements
:class:`propulse.ports.posting_matches.MatchHydrationRepository`. Each method is one
``BEGIN IMMEDIATE`` unit of work, so a decision is never stored without its text, nor a text
without its decision:

- :meth:`StoreMatchHydrations.confirm` checks the Offer is still ``snippet_only`` (a
  compare-and-set inside the unit), stores the posting's text and apply URL as ``driven``,
  creates the ``identified`` Application on a first hydration and appends the ``confirmed``
  decision;
- :meth:`StoreMatchHydrations.revert` checks the Offer is still ``driven`` with that text,
  refuses a submitted Application (``MatchKeptSubmitted``), clears the text and the apply URL
  (``snippet_only`` again), appends the ``rejected`` decision and records the Application's
  ``posting_rejected`` transition back to ``identified``.

Anything refused or failing writes nothing.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from propulse.adapters.store.applications import (
    ApplicationRow,
    ensure_application,
    to_application,
)
from propulse.adapters.store.offers import OfferRow, offer_is_hidden, to_offer
from propulse.adapters.store.packages import PackageSnapshotRow
from propulse.adapters.store.posting_matches import PostingMatchDecisionRow
from propulse.adapters.store.sessions import StoreSessions
from propulse.adapters.store.transitions import ApplicationTransitionRow
from propulse.domain.applications import (
    ApplicationAction,
    ApplicationStatus,
    transition,
)
from propulse.domain.ids import uuid7
from propulse.domain.offers import Hydration, OfferHydration
from propulse.domain.posting_match import NewMatchDecision, Reverted
from propulse.domain.prefill import is_submitted
from propulse.observability import format_timestamp
from propulse.ports.errors import MatchKeptSubmitted, StoreError, StoreUnavailable
from propulse.ports.posting_matches import MatchHydrationRepository

type Clock = Callable[[], datetime]

_WRITE_FAILED: Final = "the store failed to record the match and its text"
SNIPPET_ONLY: Final[Hydration] = "snippet_only"
DRIVEN: Final[Hydration] = "driven"


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _latest_version(session: Session, application_id: str) -> int | None:
    newest = (
        select(PackageSnapshotRow.package_version)
        .where(PackageSnapshotRow.application_id == application_id)
        .order_by(PackageSnapshotRow.package_version.desc())
        .limit(1)
    )
    return session.scalars(newest).first()


class StoreMatchHydrations:
    """Writes a confirmation or a take-back together with the Offer's text."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``decided_at`` and ``at``.
        """
        self._sessions = sessions
        self._clock = clock

    def _decision_row(self, decision: NewMatchDecision) -> PostingMatchDecisionRow:
        return PostingMatchDecisionRow(
            id=str(uuid7()),
            offer_id=str(decision.offer_id),
            url=decision.url,
            rank=decision.rank,
            run_key=decision.run_key,
            decision=decision.decision.value,
            actor=decision.actor,
            decided_at=format_timestamp(self._clock()),
            reason=None if decision.reason is None else decision.reason.value,
        )

    def confirm(
        self, decision: NewMatchDecision, *, description: str, apply_url: str
    ) -> OfferHydration | None:
        """See the port.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                session = uow.session
                row = session.get(OfferRow, str(decision.offer_id))
                if row is None or row.hydration != SNIPPET_ONLY:
                    return None
                row.description, row.hydration, row.apply_url = description, DRIVEN, apply_url
                session.flush()
                created = ensure_application(session, row.id)
                session.add(self._decision_row(decision))
                session.flush()
                offer = to_offer(row, hidden=offer_is_hidden(session, row.id))
                uow.commit()
                return OfferHydration(
                    offer=offer, previous=SNIPPET_ONLY, application_created=created
                )
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def revert(self, decision: NewMatchDecision, *, description: str) -> Reverted | None:
        """See the port.

        Raises:
            MatchKeptSubmitted: Its Application is marked submitted; nothing was written.
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                session = uow.session
                row = session.get(OfferRow, str(decision.offer_id))
                if row is None or row.hydration != DRIVEN or row.description != description:
                    return None
                application = session.scalars(
                    select(ApplicationRow).where(ApplicationRow.offer_id == row.id)
                ).first()
                status = None if application is None else ApplicationStatus(application.status)
                if status is not None and is_submitted(status):
                    raise MatchKeptSubmitted(row.display_no)
                row.hydration, row.description, row.apply_url = SNIPPET_ONLY, None, None
                session.add(self._decision_row(decision))
                if application is not None and status is not None:
                    status = self._back_to_identified(session, application, status)
                session.flush()
                offer = to_offer(row, hidden=offer_is_hidden(session, row.id))
                uow.commit()
                return Reverted(offer=offer, application_status=status)
        except (MatchKeptSubmitted, StoreError):
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def _back_to_identified(
        self, session: Session, application: ApplicationRow, status: ApplicationStatus
    ) -> ApplicationStatus:
        """Record ``posting_rejected`` on the Application; the caller commits."""
        action = ApplicationAction.POSTING_REJECTED
        target = transition(to_application(application), action)
        application.status = target.value
        session.add(
            ApplicationTransitionRow(
                id=str(uuid7()),
                application_id=application.id,
                action=action.value,
                from_status=status.value,
                to_status=target.value,
                package_version=_latest_version(session, application.id),
                at=format_timestamp(self._clock()),
            )
        )
        return target


# mypy --strict checks here that the store satisfies the port.
_MATCH_HYDRATIONS_PORT: Final[type[MatchHydrationRepository]] = StoreMatchHydrations
