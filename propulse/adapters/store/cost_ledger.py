"""The cost ledger: ``cost_ledger`` rows, append-only (story 2.2, AD-4).

:class:`StoreCostLedger` implements :class:`propulse.ports.cost.CostLedger` on the domain unit
of work, never the audit session: spend is domain state the cap is enforced on. Migration
``0005`` triggers reject every update and delete; migration ``0008`` adds the nullable
``endpoint`` (story 2.12). Money is summed in SQL as integers.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from pydantic import ValidationError
from sqlalchemy import Boolean, Integer, Text, func, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.cost import CostEntry, RoleSpend, month_of
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.cost import CostLedger
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the cost ledger"
_WRITE_FAILED: Final = "the store failed to write to the cost ledger"
_BAD_RUN_KEY: Final = "a cache hit needs two run keys of 16 lowercase hexadecimal characters"


class CostLedgerRow(StoreBase):
    """One ``cost_ledger`` row."""

    __tablename__ = "cost_ledger"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    occurred_at: Mapped[str] = mapped_column(Text)
    month: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    endpoint: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer)
    output_tokens: Mapped[int] = mapped_column(Integer)
    cost_micro_eur: Mapped[int] = mapped_column(Integer)
    cache_hit_of: Mapped[str | None] = mapped_column(Text, nullable=True)
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_row(entry: CostEntry) -> CostLedgerRow:
    """Build a new row for ``entry``, with a fresh UUIDv7."""
    return CostLedgerRow(
        id=str(uuid7()),
        occurred_at=format_timestamp(entry.occurred_at),
        month=entry.month,
        role=entry.role,
        provider=entry.provider,
        model=entry.model,
        endpoint=entry.endpoint,
        run_key=entry.run_key,
        input_tokens=entry.input_tokens,
        output_tokens=entry.output_tokens,
        cost_micro_eur=entry.cost_micro_eur,
        cache_hit_of=entry.cache_hit_of,
        estimated=entry.estimated,
    )


class StoreCostLedger:
    """Appends spend entries and sums them by month."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the ledger to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for cache-hit entries.
        """
        self._sessions = sessions
        self._clock = clock

    def month_to_date(self, month: str) -> int:
        """The total cost recorded in ``month``, in micro-euros.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure.
        """
        statement = select(func.coalesce(func.sum(CostLedgerRow.cost_micro_eur), 0)).where(
            CostLedgerRow.month == month
        )
        try:
            with self._sessions.unit_of_work() as uow:
                return int(uow.session.scalar(statement) or 0)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def record(self, entry: CostEntry) -> None:
        """Append ``entry`` and commit it.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(to_row(entry))
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        """Append a zero-cost entry for ``run_key`` that references ``original_run_key``.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: A run key is malformed, or any other failure; nothing was written.
        """
        now = self._clock()
        try:
            entry = CostEntry(
                occurred_at=now,
                month=month_of(now),
                role=role,
                run_key=run_key,
                cache_hit_of=original_run_key,
            )
        except ValidationError:  # names no value: the message is fixed
            raise StoreError(_BAD_RUN_KEY) from None
        self.record(entry)

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        """Each role's entries, tokens and cost in ``month``, per provider and endpoint.

        Ordered by role name, then provider, then endpoint.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure.
        """
        statement = (
            select(
                CostLedgerRow.role,
                CostLedgerRow.provider,
                CostLedgerRow.endpoint,
                func.count(),
                func.sum(CostLedgerRow.input_tokens),
                func.sum(CostLedgerRow.output_tokens),
                func.sum(CostLedgerRow.cost_micro_eur),
            )
            .where(CostLedgerRow.month == month)
            .group_by(CostLedgerRow.role, CostLedgerRow.provider, CostLedgerRow.endpoint)
            .order_by(CostLedgerRow.role, CostLedgerRow.provider, CostLedgerRow.endpoint)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                rows = uow.session.execute(statement).all()
                return tuple(
                    RoleSpend(
                        role=role,
                        provider=provider,
                        endpoint=endpoint,
                        calls=int(calls),
                        input_tokens=int(input_tokens or 0),
                        output_tokens=int(output_tokens or 0),
                        cost_micro_eur=int(cost or 0),
                    )
                    for role, provider, endpoint, calls, input_tokens, output_tokens, cost in rows
                )
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_COST_PORT: Final[type[CostLedger]] = StoreCostLedger
