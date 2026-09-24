"""The cost ledger port: an append-only record of every model request's spend (AD-4).

The LLM gateway reads the month-to-date total before each cloud request and records one entry
after each provider request that reported usage; the ``cost`` command reads the breakdown.
All money is integer micro-euros; months are UTC ``YYYY-MM``.
"""

from typing import Protocol

from propulse.domain.cost import CostEntry, RoleSpend


class CostLedger(Protocol):
    """Append-only spend entries, summed by month."""

    def month_to_date(self, month: str) -> int:
        """The total cost recorded in ``month``, in micro-euros.

        Raises:
            StoreError: The ledger could not be read.
        """
        ...

    def record(self, entry: CostEntry) -> None:
        """Append ``entry``.

        Raises:
            StoreError: The entry could not be written; nothing was.
        """
        ...

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        """Append a zero-cost entry for a stage-cache hit that reused ``original_run_key``.

        Raises:
            StoreError: A run key is not 16 lowercase hex characters, or the entry could not
                be written; nothing was.
        """
        ...

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        """Each role's calls, tokens and cost in ``month``, per provider and endpoint, by role.

        Raises:
            StoreError: The ledger could not be read.
        """
        ...
