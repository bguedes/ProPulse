"""The versioned criteria store: ``criteria_versions`` (story 2.4).

:class:`StoreCriteria` implements :class:`propulse.ports.scoring.CriteriaRepository` on the domain
unit of work. Versions are append-only (migration ``0007`` triggers); the next number is read
and the row inserted in one transaction. Criteria are only ever what Bruno stated.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from pydantic import ValidationError
from sqlalchemy import Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.scoring import Criteria, CriteriaVersion
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.scoring import CriteriaRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the criteria"
_WRITE_FAILED: Final = "the store failed to write the criteria"
_ROW_INVALID: Final = "a criteria_versions row could not be read back"


class CriteriaVersionRow(StoreBase):
    """One ``criteria_versions`` row; the criteria are JSON text."""

    __tablename__ = "criteria_versions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    created_at: Mapped[str] = mapped_column(Text)
    criteria: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_criteria_version(row: CriteriaVersionRow) -> CriteriaVersion:
    """Rebuild the stored version from ``row``.

    Raises:
        StoreError: The row does not hold valid criteria. The message names no content.
    """
    try:
        return CriteriaVersion(
            version=row.version,
            created_at=row.created_at,
            criteria=Criteria.model_validate_json(row.criteria),
        )
    except ValidationError as err:
        raise StoreError(_ROW_INVALID) from err


class StoreCriteria:
    """Reads and appends criteria versions."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, criteria: Criteria) -> CriteriaVersion:
        """Store ``criteria`` as the next version.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:  # the write lock first
                session = uow.session
                latest = session.scalar(_latest())
                row = CriteriaVersionRow(
                    id=str(uuid7()),
                    version=(0 if latest is None else latest.version) + 1,
                    created_at=format_timestamp(self._clock()),
                    criteria=criteria.model_dump_json(),
                )
                session.add(row)
                session.flush()
                version = to_criteria_version(row)
                uow.commit()
                return version
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def current(self) -> CriteriaVersion | None:
        """The latest version, or ``None`` before the first."""
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalar(_latest())
                return None if row is None else to_criteria_version(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


def _latest() -> Select[tuple[CriteriaVersionRow]]:
    """Select the row with the highest version."""
    return select(CriteriaVersionRow).order_by(CriteriaVersionRow.version.desc()).limit(1)


# mypy --strict checks here that the store satisfies the port.
_CRITERIA_PORT: Final[type[CriteriaRepository]] = StoreCriteria
