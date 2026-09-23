"""The audit query port: which entries to read back, and the interface that reads them.

It lives next to :class:`propulse.observability.sink.AuditSink` for the same reason: ``ports``
may not import ``observability``, where :class:`AuditEntry` lives, so the ring owns its own
outbound interfaces. The store adapter implements :class:`AuditQuery` and filters in SQL.
Archived entries are never read here; they stay opaque until the Epic 5 viewer.
"""

from datetime import UTC, datetime
from typing import Final, Protocol, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from propulse.domain.components import Component
from propulse.observability.envelope import AuditEntry

SINCE_BEFORE_UNTIL: Final = "since must come before until"


class AuditCriteria(BaseModel):
    """Which audit entries to return; every unset field matches everything.

    Attributes:
        component: Only entries of this component.
        since: Only entries at or after this moment (inclusive), in UTC.
        until: Only entries before this moment (exclusive), in UTC.
        offer_id: Only entries about this offer.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    component: Component | None = None
    since: datetime | None = None
    until: datetime | None = None
    offer_id: UUID | None = None

    @field_validator("since", "until")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("since and until must be timezone-aware")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _since_before_until(self) -> Self:
        if self.since is not None and self.until is not None and self.since >= self.until:
            raise ValueError(SINCE_BEFORE_UNTIL)
        return self


class AuditQuery(Protocol):
    """Reads audit entries back from where the sink persisted them."""

    def find(self, criteria: AuditCriteria) -> list[AuditEntry]:
        """Return every live entry matching ``criteria``, oldest first.

        Args:
            criteria: The filters to apply.

        Returns:
            The full entries, ``detail`` included, ordered by timestamp, then id.

        Raises:
            StoreError: The entries could not be read.
        """
        ...
