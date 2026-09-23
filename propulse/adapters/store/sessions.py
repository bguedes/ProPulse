"""The store's two session paths: the domain unit of work and the append-only audit session.

Both come from :class:`StoreSessions`, which holds the only two ``sessionmaker`` objects in the
codebase, bound to the one keyed engine.

SQLite admits one writer, WAL included. An audit append made while a unit of work from the
same :class:`StoreSessions` is open would wait on that unit of work's write lock, so it is
buffered instead and written in its own session right after the unit of work exits, whether
it committed or rolled back. That ordering is also why a failure record survives a rollback.
"""

import threading
from types import TracebackType
from typing import Final, Self

from sqlalchemy import Engine, event, inspect
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import ORMExecuteState, Session, sessionmaker

from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.store import AuditLog, UnitOfWork

_APPEND_ONLY: Final = "the audit session is append-only: updates and deletes are rejected"
_NOT_TRANSIENT: Final = "the audit session appends only new, never-persisted mapped rows"
_ALREADY_BUFFERED: Final = "this audit row is already waiting to be written"


def _translate(err: SQLAlchemyError, action: str) -> StoreError:
    """Map a SQLAlchemy error onto a typed store error with a message free of SQL and data."""
    if isinstance(err, OperationalError):
        return StoreUnavailable(f"the store failed to {action}")
    return StoreError(f"the store failed to {action}")


def _lost_message(count: int) -> str:
    """Name how many deferred audit rows could not be written."""
    noun = "row was" if count == 1 else "rows were"
    return f"{count} deferred audit {noun} lost: writing them after the unit of work failed"


def _reject_updates_and_deletes(session: Session, flush_context: object, instances: object) -> None:
    """``before_flush`` guard of the audit session: only new rows may be flushed.

    Raises:
        StoreError: The flush would update or delete a row.
    """
    updated = any(session.is_modified(instance) for instance in session.dirty)
    if updated or session.deleted:
        raise StoreError(_APPEND_ONLY)


def _reject_bulk_writes(state: ORMExecuteState) -> None:
    """``do_orm_execute`` guard of the audit session: only reads and inserts may execute.

    Raises:
        StoreError: The statement is an update, a delete, or raw SQL.
    """
    if not (state.is_select or state.is_insert):
        raise StoreError(_APPEND_ONLY)


def _require_transient(row: object) -> None:
    """Accept only a mapped instance that has never been attached to a session.

    Raises:
        StoreError: ``row`` is not mapped, or it is pending, persistent or detached.
    """
    state = inspect(row, raiseerr=False)
    if state is None or not getattr(state, "transient", False):
        raise StoreError(_NOT_TRANSIENT)


def _close(session: Session, action: str) -> StoreError | None:
    """Close ``session``; return the translated failure instead of raising it."""
    try:
        session.close()
    except SQLAlchemyError as err:
        error = _translate(err, action)
        error.__cause__ = err
        return error
    return None


class _AuditWriter:
    """Writes audit rows now, or buffers them while any unit of work is open.

    One lock guards the counter, the buffer and every audit write, so no unit of work can
    open while an audit write holds SQLite's write lock, and rows reach the table in append
    order even across threads.
    """

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self._factory = factory
        self._lock = threading.Lock()
        self._open_units = 0
        self._pending: list[object] = []

    def unit_opened(self) -> None:
        """Record that a unit of work is open, so appends are deferred."""
        with self._lock:
            self._open_units += 1

    def unit_closed(self) -> StoreError | None:
        """Record that a unit of work closed; write the buffer once none is open.

        Returns:
            The failure naming how many buffered rows were lost, or ``None``.
        """
        with self._lock:
            self._open_units -= 1
            if self._open_units > 0 or not self._pending:
                return None
            rows, self._pending = self._pending, []
            try:
                self._write(rows)
            except Exception as err:  # every failure here loses the rows, so count them
                lost = StoreError(_lost_message(len(rows)))
                lost.__cause__ = err
                return lost
            return None

    def append(self, row: object) -> None:
        """Write ``row`` now, or buffer it while a unit of work is open.

        Raises:
            StoreError: The row is not transient, is already buffered, or writing it failed.
        """
        _require_transient(row)
        with self._lock:
            if any(pending is row for pending in self._pending):
                raise StoreError(_ALREADY_BUFFERED)
            if self._open_units > 0:
                self._pending = [*self._pending, row]
                return
            self._write([row])

    def _write(self, rows: list[object]) -> None:
        """Insert ``rows`` in order, in one session, and commit them together.

        The caller holds ``_lock``.

        Raises:
            StoreError: The rows could not be written; none of them was committed.
        """
        session = self._factory()
        failure: StoreError | None = None
        try:
            for row in rows:
                session.add(row)
                session.flush()  # one flush per row keeps append order across tables
            session.commit()
        except SQLAlchemyError as err:
            failure = _translate(err, "append an audit row")
            failure.__cause__ = err
        except StoreError as err:
            failure = err
        finally:
            cleanup = _close(session, "close the audit session")
        if failure is not None:
            if cleanup is not None:
                failure.add_note("closing the audit session also failed")
            raise failure
        if cleanup is not None:
            raise cleanup


class SqlAlchemyUnitOfWork:
    """The domain unit of work: commits only on an explicit ``commit()``.

    Leaving the context without committing rolls back, whether or not an exception is raised.
    Audit rows appended while it is open are written right after it exits.
    """

    def __init__(self, factory: sessionmaker[Session], audit: _AuditWriter) -> None:
        """Bind the unit of work to the domain session factory and the audit writer.

        Args:
            factory: The domain ``sessionmaker`` held by :class:`StoreSessions`.
            audit: The audit writer of the same :class:`StoreSessions`.
        """
        self._factory = factory
        self._audit = audit
        self._session: Session | None = None

    @property
    def session(self) -> Session:
        """The open session, for repositories inside the store adapter.

        Raises:
            StoreError: The unit of work has not been entered.
        """
        if self._session is None:
            raise StoreError("the unit of work is not open")
        return self._session

    def __enter__(self) -> Self:
        """Open a fresh session.

        Returns:
            The unit of work itself.

        Raises:
            StoreError: The unit of work is already open.
        """
        if self._session is not None:
            raise StoreError("the unit of work is already open")
        self._session = self._factory()
        self._audit.unit_opened()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Roll back anything not committed, close the session, then write deferred audit rows.

        Raises:
            StoreError: The rollback or close failed, or deferred audit rows were lost, and no
                other exception was in flight. When one was, it propagates with a note instead.
        """
        session, self._session = self.session, None
        try:
            cleanup = self._release(session)
        except BaseException as err:
            lost_on_error = self._audit.unit_closed()
            if lost_on_error is not None:
                err.add_note(str(lost_on_error))
            raise
        lost = self._audit.unit_closed()
        failures = [failure for failure in (cleanup, lost) if failure is not None]
        if not failures:
            return
        if exc is not None:
            for failure in failures:
                exc.add_note(str(failure))
            return
        primary = failures[0]
        for failure in failures[1:]:
            primary.add_note(str(failure))
        raise primary

    @staticmethod
    def _release(session: Session) -> StoreError | None:
        """Roll back and close ``session``; return the first failure instead of raising it."""
        rollback: StoreError | None = None
        try:
            session.rollback()
        except SQLAlchemyError as err:
            rollback = _translate(err, "roll back the unit of work")
            rollback.__cause__ = err
        finally:
            closed = _close(session, "close the unit of work")
        return rollback or closed

    def commit(self) -> None:
        """Commit the open transaction.

        Raises:
            StoreError: The commit failed and was rolled back; the unit of work stays usable.
        """
        session = self.session
        try:
            session.commit()
        except SQLAlchemyError as err:
            error = _translate(err, "commit the unit of work")
            try:
                session.rollback()
            except SQLAlchemyError:
                error.add_note("the rollback after the failed commit also failed")
            raise error from err

    def rollback(self) -> None:
        """Discard every change since the last commit.

        Raises:
            StoreError: The rollback failed.
        """
        try:
            self.session.rollback()
        except SQLAlchemyError as err:
            raise _translate(err, "roll back the unit of work") from err


class AuditSession:
    """Append-only writer: deferred while a unit of work is open, immediate otherwise."""

    def __init__(self, writer: _AuditWriter) -> None:
        """Bind the audit session to the audit writer of its :class:`StoreSessions`.

        Args:
            writer: The writer that owns the audit ``sessionmaker`` and the deferral buffer.
        """
        self._writer = writer

    def append(self, row: object) -> None:
        """Append ``row``.

        With no unit of work open, the row is committed before this returns. Otherwise it is
        buffered and written right after the last open unit of work exits, in append order.

        Args:
            row: A transient mapped instance.

        Raises:
            StoreError: The row is not transient, or writing it failed.
        """
        self._writer.append(row)


# mypy --strict checks here that the concrete classes satisfy their ports.
_UNIT_OF_WORK_PORT: Final[type[UnitOfWork]] = SqlAlchemyUnitOfWork
_AUDIT_LOG_PORT: Final[type[AuditLog]] = AuditSession


class StoreSessions:
    """Holds the only two ``sessionmaker`` objects, both bound to the one keyed engine."""

    def __init__(self, engine: Engine) -> None:
        """Build the domain and audit session factories.

        Args:
            engine: The keyed engine from :func:`propulse.adapters.store.engine.build_engine`.
        """
        self._domain = sessionmaker(bind=engine, expire_on_commit=False)
        self._audit = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        event.listen(self._audit, "before_flush", _reject_updates_and_deletes)
        event.listen(self._audit, "do_orm_execute", _reject_bulk_writes)
        self._writer = _AuditWriter(self._audit)

    def unit_of_work(self) -> SqlAlchemyUnitOfWork:
        """Return a new, unopened domain unit of work."""
        return SqlAlchemyUnitOfWork(self._domain, self._writer)

    def audit(self) -> AuditSession:
        """Return the append-only audit session."""
        return AuditSession(self._writer)
