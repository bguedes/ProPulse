"""The cost ledger port: an append-only record of every model request's spend (AD-4).

The LLM gateway reads the month-to-date total before each cloud request and records one entry
after each provider request that reported usage; the ``cost`` command reads the breakdown.
All money is integer micro-euros; months are UTC ``YYYY-MM``.
"""

from typing import Protocol

from propulse.domain.cost import CostEntry, Producer, RoleSpend
from propulse.domain.llm import LlmRole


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


class ModelProducers(Protocol):
    """Which provider and model produced an artifact, read from the ledger (story 3.9A)."""

    def producer(self, run_key: str, role: LlmRole) -> Producer | None:
        """Who produced the ``role`` run under ``run_key``, from its latest ledger row.

        Only rows that name a real call count: estimated rows and rows without a provider or a
        model are skipped. When the latest counted row is a cache hit (``cache_hit_of``), it is
        followed once, to the latest real call under the key it reused; when that finds none,
        the latest real call under ``run_key`` itself answers.

        Returns:
            The provider, model and endpoint, or ``None`` when no real call is found.

        Raises:
            StoreError: The ledger could not be read.
        """
        ...
