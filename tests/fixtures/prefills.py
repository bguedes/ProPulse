"""Story 6.5's double: the pre-fill outcomes in memory, append-only."""

from dataclasses import dataclass, field
from uuid import UUID

from propulse.domain.prefill import PrefillOutcome
from propulse.domain.prefill_press import DraftingRecord
from propulse.ports.errors import StoreError


@dataclass
class MemoryPrefills:
    """An in-memory :class:`PrefillRepository`; ``fail_add`` and ``fail_read`` make it raise."""

    rows: list[tuple[UUID, PrefillOutcome]] = field(default_factory=list)
    acknowledgements: list[tuple[UUID, int, str]] = field(default_factory=list)
    drafting: list[tuple[UUID, DraftingRecord]] = field(default_factory=list)
    fail_add: bool = False
    fail_read: bool = False
    _order: list[tuple[UUID, bool]] = field(default_factory=list)

    def add(self, outcome: PrefillOutcome, *, offer_id: UUID) -> None:
        if self.fail_add:
            raise StoreError("the store failed to write a pre-fill outcome")
        self.rows = [*self.rows, (offer_id, outcome)]
        self._order = [*self._order, (outcome.application_id, False)]

    def acknowledge(
        self, application_id: UUID, *, offer_id: UUID, package_version: int, at: str
    ) -> None:
        if self.fail_add:
            raise StoreError("the store failed to write an acknowledgement")
        self.acknowledgements = [*self.acknowledgements, (application_id, package_version, at)]
        self._order = [*self._order, (application_id, True)]

    def record_drafting(
        self, application_id: UUID, *, offer_id: UUID, record: DraftingRecord
    ) -> None:
        if self.fail_add:
            raise StoreError("the store failed to write a drafting record")
        self.drafting = [*self.drafting, (application_id, record)]

    def latest_drafting(self, application_id: UUID) -> DraftingRecord | None:
        if self.fail_read:
            raise StoreError("the store failed to read the pre-fill outcomes")
        found = [record for owner, record in self.drafting if owner == application_id]
        return found[-1] if found else None

    def acknowledged(self, application_id: UUID) -> bool:
        if self.fail_read:
            raise StoreError("the store failed to read the pre-fill outcomes")
        mine = [marker for owner, marker in self._order if owner == application_id]
        return bool(mine) and mine[-1]

    def latest(self, application_id: UUID) -> PrefillOutcome | None:
        if self.fail_read:
            raise StoreError("the store failed to read the pre-fill outcomes")
        found = [outcome for _, outcome in self.rows if outcome.application_id == application_id]
        return found[-1] if found else None
