"""A test double for the Brief's markers (story 3.9A): the ledger's producers by run key."""

from propulse.domain.cost import Producer
from propulse.domain.llm import LlmRole


class MemoryProducers:
    """Producers by run key and role name; ``fail`` makes every read raise it.

    A row's value is ``(provider, model)``, or ``(provider, model, endpoint)``.
    """

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], tuple[str, ...]] = {}
        self.fail: Exception | None = None
        self.reads: list[tuple[str, LlmRole]] = []

    def producer(self, run_key: str, role: LlmRole) -> Producer | None:
        self.reads.append((run_key, role))
        if self.fail is not None:
            raise self.fail
        found = self.rows.get((run_key, role.value))
        if found is None:
            return None
        provider, model, *endpoint = found
        return Producer(provider=provider, model=model, endpoint=endpoint[0] if endpoint else None)
