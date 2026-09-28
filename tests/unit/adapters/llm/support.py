"""Shared fakes for the LLM adapter tests: a cost ledger, a usage sink, a routing, a provider."""

import json
import threading
from collections.abc import Callable, Sequence

from pydantic import BaseModel

from propulse.config.models import ModelConfig, ModelRow
from propulse.domain.cost import CostEntry, RoleSpend, TokenUsage
from propulse.domain.llm import ChatMessage, LlmRole, Provider
from propulse.ports.cost import CostLedger
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import Clock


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


SECRET_PROMPT = "Bruno's CV says: led the RAG platform at ACME"
SECRET_OUTPUT = "matches RAG and OCI"
MESSAGES = (
    ChatMessage(role="system", content="You score job offers."),
    ChatMessage(role="user", content=SECRET_PROMPT),
)
VALID = json.dumps({"score": 91, "rationale": SECRET_OUTPUT})


class Verdict(BaseModel):
    score: int
    rationale: str


type Reply = str | Exception


class ScriptedProvider:
    """A provider that plays back scripted replies, records each call and spends time.

    ``count`` is what ``count_tokens`` answers (or raises), after ``count_step`` seconds;
    ``usage``, when given, is handed to ``on_usage`` before each scripted reply, as a real
    provider does, and ``unmetered`` hands ``None`` instead (sent, no usage came back).
    """

    def __init__(
        self,
        *replies: Reply,
        clock: Clock | None = None,
        step: float = 0.0,
        enabled: bool = True,
        count: int | Exception = 1000,
        usage: TokenUsage | None = None,
        unmetered: bool = False,
        count_step: float = 0.0,
    ) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, float]] = []
        self.counts: list[str] = []
        self.count_timeouts: list[float] = []
        self.unmetered = unmetered
        self.count_step = count_step
        self.clock = clock
        self.step = step
        self.enabled = enabled
        self.count = count
        self.usage = usage
        self.requests_sent = 0

    def count_tokens(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
    ) -> int:
        self.counts.append(row.name)
        self.count_timeouts.append(timeout_s)
        if self.clock is not None:
            self.clock.now += self.count_step
        if isinstance(self.count, Exception):
            raise self.count
        return self.count

    def complete(
        self,
        row: ModelRow,
        messages: Sequence[ChatMessage],
        schema: type[BaseModel],
        timeout_s: float,
        *,
        on_usage: Callable[[TokenUsage | None], None],
    ) -> str:
        self.calls.append((row.name, timeout_s))
        self.requests_sent += 1
        if self.clock is not None:
            self.clock.now += self.step
        reply = self.replies.pop(0)
        if self.unmetered:
            on_usage(None)
        elif self.usage is not None:
            on_usage(self.usage)
        if isinstance(reply, Exception):
            raise reply
        return reply
