"""Story 6.5's double: the pre-fill outcomes in memory, append-only."""

from dataclasses import dataclass, field
from uuid import UUID

from propulse.domain.prefill import PrefillOutcome
from propulse.ports.errors import StoreError


@dataclass
class MemoryPrefills:
    """An in-memory :class:`PrefillRepository`; ``fail_add`` and ``fail_read`` make it raise."""

    rows: list[tuple[UUID, PrefillOutcome]] = field(default_factory=list)
    fail_add: bool = False
    fail_read: bool = False

    def add(self, outcome: PrefillOutcome, *, offer_id: UUID) -> None:
        if self.fail_add:
            raise StoreError("the store failed to write a pre-fill outcome")
        self.rows = [*self.rows, (offer_id, outcome)]

    def latest(self, application_id: UUID) -> PrefillOutcome | None:
        if self.fail_read:
            raise StoreError("the store failed to read the pre-fill outcomes")
        found = [outcome for _, outcome in self.rows if outcome.application_id == application_id]
        return found[-1] if found else None
