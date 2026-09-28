"""The Watcher's run records: ``watcher_runs`` (story 2.3).

:class:`StoreWatcherRuns` implements :class:`propulse.ports.mailbox.WatcherRunRepository` on the
domain unit of work. Rows are append-only (migration ``0010`` triggers), one per run; the last
run, the last ``ok`` run and the last run whose fetch completed are read by start time, then
id; :meth:`StoreWatcherRuns.snapshot` reads the last run, the last ``ok`` one and the last one
not ``interrupted`` in one unit of work. ``offending_digests`` (migration ``0011``) holds the
run's digests whose format changed, as JSON (their ``Date`` header and counts), or ``NULL`` when
there were none. Migration ``0014`` adds the ``interrupted`` status.
"""

from datetime import datetime
from typing import Final
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.watcher import (
    FETCH_COMPLETED,
    INTERRUPTED,
    DigestProblem,
    RunSnapshot,
    WatcherRun,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.mailbox import WatcherRunRepository

_READ_FAILED: Final = "the store failed to read the Watcher runs"
_WRITE_FAILED: Final = "the store failed to write the Watcher run"
_ROW_INVALID: Final = "a watcher_runs row could not be read back"
OK_STATUS: Final = "ok"
_DIGESTS: Final = TypeAdapter(tuple[DigestProblem, ...])


class WatcherRunRow(StoreBase):
    """One ``watcher_runs`` row."""

    __tablename__ = "watcher_runs"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    started_at: Mapped[str] = mapped_column(Text)
    finished_at: Mapped[str] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    messages: Mapped[int] = mapped_column(Integer)
    cards: Mapped[int] = mapped_column(Integer)
    created: Mapped[int] = mapped_column(Integer)
    duplicates: Mapped[int] = mapped_column(Integer)
    unparsed: Mapped[int] = mapped_column(Integer)
    ignored: Mapped[int] = mapped_column(Integer)
    error_kind: Mapped[str | None] = mapped_column(Text, nullable=True)
    offending_digests: Mapped[str | None] = mapped_column(Text, nullable=True)


def _digests_json(digests: tuple[DigestProblem, ...]) -> str | None:
    """The stored form of ``digests``: a JSON list, or ``None`` when there is none."""
    return _DIGESTS.dump_json(digests).decode() if digests else None


def to_run(row: WatcherRunRow) -> WatcherRun:
    """Rebuild the stored run from ``row``.

    Raises:
        StoreError: The row does not hold a valid run.
    """
    try:
        return WatcherRun(
            id=UUID(row.id),
            started_at=datetime.fromisoformat(row.started_at),
            finished_at=datetime.fromisoformat(row.finished_at),
            trigger=row.trigger,  # validated by the model
            status=row.status,  # validated by the model
            messages=row.messages,
            cards=row.cards,
            created=row.created,
            duplicates=row.duplicates,
            unparsed=row.unparsed,
            ignored=row.ignored,
            error_kind=row.error_kind,
            offending_digests=(
                ()
                if row.offending_digests is None
                else _DIGESTS.validate_json(row.offending_digests)
            ),
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


class StoreWatcherRuns:
    """Appends Watcher runs and reads the latest ones."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the repository to the store's sessions."""
        self._sessions = sessions

    def record(self, run: WatcherRun) -> None:
        """Append ``run``.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, an id already stored included; nothing was written.
        """
        row = WatcherRunRow(
            id=str(run.id),
            started_at=format_timestamp(run.started_at),
            finished_at=format_timestamp(run.finished_at),
            trigger=run.trigger,
            status=run.status,
            messages=run.messages,
            cards=run.cards,
            created=run.created,
            duplicates=run.duplicates,
            unparsed=run.unparsed,
            ignored=run.ignored,
            error_kind=run.error_kind,
            offending_digests=_digests_json(run.offending_digests),
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(row)
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest(self) -> WatcherRun | None:
        """The last run, or ``None``."""
        return self._latest(select(WatcherRunRow))

    def last_success(self) -> WatcherRun | None:
        """The last ``ok`` run, or ``None``."""
        return self._latest(select(WatcherRunRow).where(WatcherRunRow.status == OK_STATUS))

    def last_fetched(self) -> WatcherRun | None:
        """The last run whose fetch completed (``ok`` or ``format_changed``), or ``None``."""
        completed = WatcherRunRow.status.in_(sorted(FETCH_COMPLETED))
        return self._latest(select(WatcherRunRow).where(completed))

    def snapshot(self) -> RunSnapshot:
        """The last run, the last ``ok`` run and the last run not ``interrupted``, together.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                session = uow.session
                return RunSnapshot(
                    latest=_newest(session, select(WatcherRunRow)),
                    last_success=_newest(
                        session, select(WatcherRunRow).where(WatcherRunRow.status == OK_STATUS)
                    ),
                    last_settled=_newest(
                        session, select(WatcherRunRow).where(WatcherRunRow.status != INTERRUPTED)
                    ),
                )
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def _latest(self, statement: Select[tuple[WatcherRunRow]]) -> WatcherRun | None:
        try:
            with self._sessions.unit_of_work() as uow:
                return _newest(uow.session, statement)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


def _newest(session: Session, statement: Select[tuple[WatcherRunRow]]) -> WatcherRun | None:
    """The newest run ``statement`` selects, by start time then id; ``None`` when none."""
    newest = statement.order_by(WatcherRunRow.started_at.desc(), WatcherRunRow.id.desc())
    row = session.scalars(newest.limit(1)).first()
    return None if row is None else to_run(row)


# mypy --strict checks here that the store satisfies the port.
_RUNS_PORT: Final[type[WatcherRunRepository]] = StoreWatcherRuns
