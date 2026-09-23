"""The ``audit_log`` row and :class:`StoreAuditSink`, the store's :class:`AuditSink`.

Entries go through the append-only audit session, so while a unit of work is open they are
deferred and written right after it exits; a failure entry therefore survives a rollback.
The table itself, its indexes and its append-only triggers come from migration ``0002``.
"""

import json
from typing import Final

from sqlalchemy import FetchedValue, Integer, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from propulse.adapters.store.sessions import StoreSessions
from propulse.observability import AuditEntry, AuditSink

_JSON_SEPARATORS: Final = (",", ":")


class StoreBase(DeclarativeBase):
    """Metadata of the store's mapped tables; the schema itself comes from the migrations."""


class AuditLogRow(StoreBase):
    """One ``audit_log`` row: the envelope's fields, with ``payload`` and ``detail`` as JSON."""

    __tablename__ = "audit_log"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    timestamp: Mapped[str] = mapped_column(Text)
    component: Mapped[str] = mapped_column(Text)
    level: Mapped[str] = mapped_column(Text)
    event: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    offer_id: Mapped[str | None] = mapped_column(Text)
    run_key: Mapped[str | None] = mapped_column(Text)
    input_hash: Mapped[str | None] = mapped_column(Text)
    output_hash: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    cost_micro_eur: Mapped[int | None] = mapped_column(Integer)
    provider: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[str] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)
    inserted_at: Mapped[str] = mapped_column(Text, server_default=FetchedValue())
    """Set by SQLite on insert (migration ``0002``); never set from Python."""


def _to_json(value: object) -> str:
    """Serialise an already validated payload or detail object compactly, as ASCII.

    ASCII keeps a lone surrogate, which UTF-8 cannot encode, from failing the insert.
    """
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=_JSON_SEPARATORS)


def to_row(entry: AuditEntry) -> AuditLogRow:
    """Map ``entry`` onto a new, transient ``audit_log`` row.

    Args:
        entry: A validated audit entry.

    Returns:
        The row holding every field of ``entry``, ``detail`` included.
    """
    fields = entry.model_dump(mode="json")
    detail = fields.pop("detail")
    payload = fields.pop("payload")
    return AuditLogRow(
        **fields,
        payload=_to_json(payload),
        detail=None if detail is None else _to_json(detail),
    )


class StoreAuditSink:
    """Writes audit entries to ``audit_log`` through the append-only audit session."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the sink to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose audit session writes the rows.
        """
        self._audit = sessions.audit()

    def record(self, entry: AuditEntry) -> None:
        """Append ``entry``: now, or right after the open unit of work exits.

        Args:
            entry: A validated audit entry.

        Raises:
            StoreError: The row is not new, or it could not be written.
        """
        self._audit.append(to_row(entry))


# mypy --strict checks here that the sink satisfies the observability ring's interface.
_AUDIT_SINK: Final[type[AuditSink]] = StoreAuditSink
