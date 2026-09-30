"""Store ports: the domain unit of work and the append-only audit log.

The unit of work owns transaction boundaries. Nothing is committed unless ``commit()`` is
called explicitly; leaving the context without it rolls back.

The audit log only ever appends. SQLite admits one writer, WAL included, so an append made
while any unit of work is open is deferred and written right after the last open unit of work
exits, whether each committed or rolled back.
"""

from types import TracebackType
from typing import Protocol, Self


class UnitOfWork(Protocol):
    """A transaction over the domain store, used as a context manager."""

    def __enter__(self) -> Self:
        """Open the transaction.

        Returns:
            The unit of work itself.
        """
        ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Roll back anything not committed, then release the transaction.

        Raises:
            StoreError: The rollback failed, or deferred audit rows could not be written,
                while no other exception was in flight.
        """
        ...

    def commit(self) -> None:
        """Make every change made so far durable.

        Raises:
            StoreError: The commit failed; nothing was made durable.
        """
        ...

    def rollback(self) -> None:
        """Discard every change made since the last commit.

        Raises:
            StoreError: The rollback failed.
        """
        ...


class AuditLog(Protocol):
    """An append-only log: rows are added, never updated or deleted."""

    def append(self, row: object) -> None:
        """Append one new row.

        With no unit of work open, the row is committed before this returns. Otherwise it is
        buffered and written right after the last open unit of work exits, in append order.

        Args:
            row: A new, never-persisted record.

        Raises:
            StoreError: The row is not new, or it could not be written.
        """
        ...
