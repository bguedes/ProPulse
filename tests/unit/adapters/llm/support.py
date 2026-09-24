"""Shared fakes for the LLM adapter tests: an in-memory cost ledger, a usage sink, a routing."""

import threading

from propulse.config.models import ModelConfig, ModelRow
from propulse.domain.llm import LlmRole, Provider
from propulse.domain.cost import CostEntry, RoleSpend, TokenUsage
from propulse.ports.cost import CostLedger
from propulse.ports.errors import StoreUnavailable


class InMemoryLedger:
    """A cost ledger in a list; ``seed`` pre-loads a month's spend, ``broken_*`` fail."""

    def __init__(self, seed: dict[str, int] | None = None) -> None:
        self.seed = dict(seed or {})
        self.entries: list[CostEntry] = []
        self.reads: list[str] = []
        self.cache_hits: list[tuple[str, str, str]] = []
        self.broken_reads = False
        self.broken_writes = False
        self._lock = threading.Lock()

    def month_to_date(self, month: str) -> int:
        if self.broken_reads:
            raise StoreUnavailable("ledger down")
        with self._lock:
            self.reads.append(month)
            recorded = sum(e.cost_micro_eur for e in self.entries if e.month == month)
            return self.seed.get(month, 0) + recorded

    def record(self, entry: CostEntry) -> None:
        if self.broken_writes:
            raise StoreUnavailable("ledger down")
        with self._lock:
            self.entries.append(entry)

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        self.cache_hits.append((role, run_key, original_run_key))

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        return ()


_PORT: type[CostLedger] = InMemoryLedger


def ignore_usage(usage: TokenUsage | None) -> None:
    """An ``on_usage`` that drops the usage."""


def local_row(
    name: str, *, timeout_s: float = 60.0, max_retries: int = 1, **extra: object
) -> ModelRow:
    """An LM Studio row, independent of the shipped ``models.toml``."""
    return ModelRow.model_validate(
        {
            "name": name,
            "provider": Provider.LMSTUDIO,
            "model": "test/model",
            "timeout_s": timeout_s,
            "max_retries": max_retries,
            "temperature": 0.0,
            "seed": 42,
            **extra,
        }
    )


def routing(*rows: ModelRow) -> ModelConfig:
    """A routing with a default local row per role, replaced or extended by ``rows``."""
    table = {role.value: local_row(role.value) for role in LlmRole}
    table.update({row.name: row for row in rows})
    return ModelConfig(rows=table)
