"""The Applications' transitions store: ``application_transitions`` (story 3.11).

:class:`StoreApplicationTransitions` implements
:class:`propulse.ports.applications.ApplicationTransitionRepository` on the domain unit of work.
Rows are append-only (migration ``0022`` triggers).

:meth:`StoreApplicationTransitions.mark` is one ``BEGIN IMMEDIATE`` unit of work: it reads the
Application's status, checks that :data:`~propulse.domain.applications.TRANSITIONS` allows the
action, then that a package is frozen (the latest ``package_snapshots`` version) and that it is
still the version Bruno pasted (else ``PackageChanged``), updates ``applications.status`` only
where it is still the status read (a compare-and-set), then inserts the transition row naming
that version. A second mark at once waits for the write lock,
then reads the new status and is refused as an illegal transition; a compare-and-set that
matches no row is refused the same way. Any refusal or failure writes nothing.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final, cast
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import CursorResult, ForeignKey, Integer, Text, select, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from propulse.adapters.store.applications import ApplicationRow, to_application
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.packages import PackageSnapshotRow
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.applications import (
    ApplicationAction,
    ApplicationStatus,
    ApplicationTransition,
    IllegalTransition,
    transition,
)
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.applications import ApplicationTransitionRepository
from propulse.ports.errors import NotFrozen, PackageChanged, StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the Application transitions"
_WRITE_FAILED: Final = "the store failed to record the Application transition"
_ROW_INVALID: Final = "an application_transitions row could not be read back"
_NO_APPLICATION: Final = "no such Application is stored"


class ApplicationTransitionRow(StoreBase):
    """One ``application_transitions`` row."""

    __tablename__ = "application_transitions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    application_id: Mapped[str] = mapped_column(Text, ForeignKey("applications.id"))
    action: Mapped[str] = mapped_column(Text)
    from_status: Mapped[str] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    package_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_transition(row: ApplicationTransitionRow) -> ApplicationTransition:
    """Rebuild the stored transition from ``row``.

    Raises:
        StoreError: The row does not hold a valid transition. The message names no content.
    """
    try:
        return ApplicationTransition(
            application_id=UUID(row.application_id),
            action=row.action,  # validated by the model
            from_status=row.from_status,  # validated by the model
            to_status=row.to_status,  # validated by the model
            package_version=row.package_version,
            at=row.at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def _latest_version(session: Session, application_id: str) -> int | None:
    """The Application's highest frozen package version, or ``None`` before its first copy."""
    newest = (
        select(PackageSnapshotRow.package_version)
        .where(PackageSnapshotRow.application_id == application_id)
        .order_by(PackageSnapshotRow.package_version.desc())
        .limit(1)
    )
    return session.scalars(newest).first()


def _current_status(session: Session, application_id: str) -> ApplicationStatus:
    """The Application's status as stored now.

    Raises:
        StoreError: No such Application is stored, or its row is invalid.
    """
    row = session.get(ApplicationRow, application_id, populate_existing=True)
    if row is None:
        raise StoreError(_NO_APPLICATION)
    return to_application(row).status


class StoreApplicationTransitions:
    """Applies the named actions to the Applications and records each one, append-only."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``at``.
        """
        self._sessions = sessions
        self._clock = clock

    def mark(
        self, application_id: UUID, action: ApplicationAction, package_version: int
    ) -> ApplicationTransition:
        """Apply ``action`` to the Application and record it, in one unit of work.

        Args:
            application_id: The Application.
            action: The named action.
            package_version: The frozen version Bruno pasted; recorded when it is the latest.

        Raises:
            NotFrozen: No package of the Application is frozen; nothing was written.
            PackageChanged: The latest frozen version is not ``package_version``; nothing was
                written.
            IllegalTransition: ``action`` is not allowed from its status, a lost race included;
                nothing was written.
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure, or no such Application; nothing was written.
        """
        key = str(application_id)
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                session = uow.session
                row = session.get(ApplicationRow, key)
                if row is None:
                    raise StoreError(_NO_APPLICATION)
                application = to_application(row)
                target = transition(application, action)
                version = _latest_version(session, key)
                if version is None:
                    raise NotFrozen
                if version != package_version:
                    raise PackageChanged(package_version, version)
                changed = cast(
                    CursorResult[Any],
                    session.execute(
                        update(ApplicationRow)
                        .where(
                            ApplicationRow.id == key,
                            ApplicationRow.status == application.status.value,
                        )
                        .values(status=target.value)
                        .execution_options(synchronize_session=False)
                    ),
                )
                if changed.rowcount != 1:  # another writer moved it first
                    raise IllegalTransition(_current_status(session, key), action)
                stored = ApplicationTransitionRow(
                    id=str(uuid7()),
                    application_id=key,
                    action=action.value,
                    from_status=application.status.value,
                    to_status=target.value,
                    package_version=version,
                    at=format_timestamp(self._clock()),
                )
                session.add(stored)
                session.flush()
                marked = to_transition(stored)
                uow.commit()
                return marked
        except (NotFrozen, PackageChanged, IllegalTransition, StoreError):
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def submitted(self, application_id: UUID) -> ApplicationTransition | None:
        """The Application's ``mark_submitted`` transition, or ``None``."""
        latest = (
            select(ApplicationTransitionRow)
            .where(
                ApplicationTransitionRow.application_id == str(application_id),
                ApplicationTransitionRow.action == ApplicationAction.MARK_SUBMITTED.value,
            )
            .order_by(ApplicationTransitionRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(latest).first()
                return None if row is None else to_transition(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_TRANSITIONS_PORT: Final[type[ApplicationTransitionRepository]] = StoreApplicationTransitions
