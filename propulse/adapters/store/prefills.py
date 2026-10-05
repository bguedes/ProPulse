"""The pre-fill outcomes (story 6.5): ``prefills``, append-only.

:class:`StorePrefills` implements :class:`propulse.ports.prefills.PrefillRepository`:
:meth:`~StorePrefills.add` appends one row per pre-fill, against the Application and the package
version it typed from; :meth:`~StorePrefills.latest` answers the Application's highest id. A row
is never changed nor deleted (migration ``0035``'s triggers), and it holds no typed value.
"""

from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ForeignKey, Integer, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.prefill import PrefillOutcome
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.prefills import PrefillRepository

_READ_FAILED: Final = "the store failed to read the pre-fill outcomes"
_WRITE_FAILED: Final = "the store failed to write a pre-fill outcome"
_ROW_INVALID: Final = "a prefills row could not be read back"


class PrefillRow(StoreBase):
    """One ``prefills`` row: one pre-fill of one Application's form (story 6.5)."""

    __tablename__ = "prefills"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    application_id: Mapped[str] = mapped_column(Text, ForeignKey("applications.id"))
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    package_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


class StorePrefills:
    """Appends and reads the pre-fill outcomes."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The store's sessions.
        """
        self._sessions = sessions

    def add(self, outcome: PrefillOutcome, *, offer_id: UUID) -> None:
        """Append ``outcome``; see the port."""
        row = PrefillRow(
            id=str(uuid7()),
            application_id=str(outcome.application_id),
            offer_id=str(offer_id),
            package_version=outcome.package_version,
            status=None if outcome.status is None else outcome.status.value,
            outcome=outcome.model_dump_json(),
            created_at=outcome.at,
        )
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest(self, application_id: UUID) -> PrefillOutcome | None:
        """The Application's latest outcome; see the port."""
        statement = (
            select(PrefillRow.outcome)
            .where(PrefillRow.application_id == str(application_id))
            .order_by(PrefillRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = uow.session.scalars(statement).first()
            return None if stored is None else PrefillOutcome.model_validate_json(stored)
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_PREFILL_PORT: Final[type[PrefillRepository]] = StorePrefills
