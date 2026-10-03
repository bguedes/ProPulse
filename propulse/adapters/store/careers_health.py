"""The careers health store: ``careers_health`` (story 8.5).

:class:`StoreCareersHealth` implements
:class:`propulse.ports.careers_health.CareersHealthRepository` on the domain unit of work. Rows
are append-only (migration ``0026`` triggers). A source's latest row is its highest id (UUIDv7,
so the last written); its current degraded streak is every row after its latest ``ok`` one,
all of them ``degraded`` by construction.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from sqlalchemy import ColumnElement, Select, Text, and_, func, or_, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.careers import (
    DegradedSource,
    HealthChange,
    HealthObservation,
    HealthSource,
    HealthStatus,
)
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.careers_health import CareersHealthRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the careers health"
_WRITE_FAILED: Final = "the store failed to record the careers health"
_ROW_INVALID: Final = "a careers_health row could not be read back"
_INVALID_OBSERVATION: Final = "a degraded observation names its cause, an ok one none"


class CareersHealthRow(StoreBase):
    """One ``careers_health`` row."""

    __tablename__ = "careers_health"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    employer: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_key: Mapped[str] = mapped_column(Text)
    observed_at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


class StoreCareersHealth:
    """Appends careers health observations and answers which sources are degraded."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``observed_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, observation: HealthObservation) -> HealthChange:
        """Append ``observation``; whether it opens or closes a degraded streak (see the port).

        Raises:
            ValueError: A ``degraded`` observation without a cause, or an ``ok`` one with one.
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        degraded = observation.status is HealthStatus.DEGRADED
        if degraded != (observation.cause is not None):
            raise ValueError(_INVALID_OBSERVATION)
        row = CareersHealthRow(
            id=str(uuid7()),
            employer=observation.employer,
            source=observation.source.value,
            status=observation.status.value,
            cause=observation.cause,
            run_key=observation.run_key,
            observed_at=format_timestamp(self._clock()),
        )
        pair = _pair(observation.employer, observation.source)
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                before = uow.session.scalar(
                    select(CareersHealthRow.status)
                    .where(*pair)
                    .order_by(CareersHealthRow.id.desc())
                    .limit(1)
                )
                since = None
                if not degraded and before == HealthStatus.DEGRADED.value:
                    since = uow.session.scalar(_streak_start(pair))
                uow.session.add(row)
                uow.session.flush()
                uow.commit()
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err
        return HealthChange(
            opened=degraded and before != HealthStatus.DEGRADED.value, recovered_since=since
        )

    def latest_status(self, employer: str, source: HealthSource) -> HealthStatus | None:
        """The status of the source's latest row (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a status that does not read back.
        """
        query = (
            select(CareersHealthRow.status)
            .where(*_pair(employer, source))
            .order_by(CareersHealthRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                found = uow.session.scalar(query)
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        if found is None:
            return None
        try:
            return HealthStatus(found)
        except ValueError as err:
            raise StoreError(_ROW_INVALID) from err

    def degraded_now(self) -> list[DegradedSource]:
        """Every source whose latest row is ``degraded``, by employer then source (see the port).

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, or a row that does not read back.
        """
        health = CareersHealthRow
        last_ok = (
            select(health.employer, health.source, func.max(health.id).label("ok_id"))
            .where(health.status == HealthStatus.OK.value)
            .group_by(health.employer, health.source)
            .subquery()
        )
        streaks = (
            select(func.min(health.observed_at), func.max(health.id))
            .outerjoin(
                last_ok,
                and_(last_ok.c.employer == health.employer, last_ok.c.source == health.source),
            )
            .where(or_(last_ok.c.ok_id.is_(None), health.id > last_ok.c.ok_id))
            .group_by(health.employer, health.source)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                since = {latest: first for first, latest in uow.session.execute(streaks)}
                rows = (
                    uow.session.scalars(select(health).where(health.id.in_(since))) if since else ()
                )
                found = [_degraded(row, since[row.id]) for row in rows]
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return sorted(found, key=lambda entry: (entry.employer, entry.source.value))


def _pair(employer: str, source: HealthSource) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """The conditions selecting one employer source's rows."""
    return CareersHealthRow.employer == employer, CareersHealthRow.source == source.value


def _streak_start(pair: tuple[ColumnElement[bool], ColumnElement[bool]]) -> Select[tuple[str]]:
    """When the source's current degraded streak began: its first row after its last ``ok``."""
    last_ok = (
        select(func.max(CareersHealthRow.id))
        .where(*pair, CareersHealthRow.status == HealthStatus.OK.value)
        .scalar_subquery()
    )
    return select(func.min(CareersHealthRow.observed_at)).where(
        *pair, or_(last_ok.is_(None), CareersHealthRow.id > last_ok)
    )


def _degraded(row: CareersHealthRow, since: str) -> DegradedSource:
    """The degraded source ``row`` (the latest of its streak) stands for.

    Raises:
        StoreError: The row is not a valid ``degraded`` row. The message names no content.
    """
    if row.status != HealthStatus.DEGRADED.value or row.cause is None:
        raise StoreError(_ROW_INVALID)
    try:
        source = HealthSource(row.source)
    except ValueError as err:
        raise StoreError(_ROW_INVALID) from err
    return DegradedSource(row.employer, source, row.cause, since)


# mypy --strict checks here that the store satisfies the port.
_CAREERS_HEALTH_PORT: Final[type[CareersHealthRepository]] = StoreCareersHealth
