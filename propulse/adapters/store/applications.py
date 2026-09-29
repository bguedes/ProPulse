"""The applications store: ``applications`` (story 3.2).

:class:`StoreApplications` implements :class:`propulse.ports.applications.ApplicationRepository`
on the domain unit of work. :func:`ensure_application` is what the Offer store calls, inside the
unit of work of a hydration, to create an Offer's Application once: ``offer_id`` is unique, and
``created_at`` is set by SQLite.
"""

from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import FetchedValue, ForeignKey, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.applications import INITIAL_STATUS, Application
from propulse.domain.ids import uuid7
from propulse.ports.applications import ApplicationRepository
from propulse.ports.errors import StoreError, StoreUnavailable

_READ_FAILED: Final = "the store failed to read the Applications"
_ROW_INVALID: Final = "an applications row could not be read back"


class ApplicationRow(StoreBase):
    """One ``applications`` row."""

    __tablename__ = "applications"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"), unique=True)
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, server_default=FetchedValue())


def to_application(row: ApplicationRow) -> Application:
    """Rebuild the stored Application from ``row``.

    Raises:
        StoreError: The row does not hold a valid Application. The message names no content.
    """
    try:
        return Application(
            id=UUID(row.id),
            offer_id=UUID(row.offer_id),
            status=row.status,  # validated by the model
            created_at=row.created_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def ensure_application(session: Session, offer_id: str) -> bool:
    """Create the Offer's ``identified`` Application unless it has one; the caller commits.

    Returns:
        Whether a row was added.
    """
    found = session.scalars(select(ApplicationRow.id).where(ApplicationRow.offer_id == offer_id))
    if found.first() is not None:
        return False
    session.add(ApplicationRow(id=str(uuid7()), offer_id=offer_id, status=INITIAL_STATUS.value))
    session.flush()
    return True


class StoreApplications:
    """Reads the Applications."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the repository to the store's sessions."""
        self._sessions = sessions

    def for_offer(self, offer_id: UUID) -> Application | None:
        """The Offer's Application, or ``None``."""
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(
                    select(ApplicationRow).where(ApplicationRow.offer_id == str(offer_id))
                ).first()
                return None if row is None else to_application(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_APPLICATIONS_PORT: Final[type[ApplicationRepository]] = StoreApplications
