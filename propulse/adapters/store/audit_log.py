"""The ``audit_log`` and ``audit_archive`` rows, the store's :class:`AuditSink` and query.

Entries go through the append-only audit session, so while a unit of work is open they are
deferred and written right after it exits; a failure record therefore survives a rollback.
The table itself, its indexes and its append-only triggers come from migration ``0002``;
``audit_archive`` and its triggers come from migration ``0003``.

:class:`StoreAuditQuery` reads live ``audit_log`` rows back, filtering in SQL. It never reads
``audit_archive``: archives stay opaque until the Epic 5 viewer.
"""

import json
from datetime import datetime, timedelta
from typing import Any, Final

from pydantic import ValidationError
from sqlalchemy import FetchedValue, Integer, LargeBinary, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from propulse.adapters.store.sessions import StoreSessions
from propulse.observability import (
    AuditCriteria,
    AuditEntry,
    AuditQuery,
    AuditSink,
    format_timestamp,
)
from propulse.ports.errors import StoreError, StoreUnavailable

_JSON_SEPARATORS: Final = (",", ":")
_JSON_COLUMNS: Final = frozenset({"payload", "detail"})
_READ_FAILED: Final = "the store failed to read the audit log"
_ROW_INVALID: Final = "an audit_log row could not be read back as an audit entry"
_ONE_MS: Final = timedelta(milliseconds=1)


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


class AuditArchiveRow(StoreBase):
    """One ``audit_archive`` row: compacted ``audit_log`` rows, as one compressed blob."""

    __tablename__ = "audit_archive"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    archived_at: Mapped[str] = mapped_column(Text)
    first_timestamp: Mapped[str] = mapped_column(Text)
    last_timestamp: Mapped[str] = mapped_column(Text)
    first_inserted_at: Mapped[str] = mapped_column(Text)
    last_inserted_at: Mapped[str] = mapped_column(Text)
    cutoff: Mapped[str] = mapped_column(Text)
    """The 90-day cutoff SQLite computed when it selected the archived rows."""
    row_count: Mapped[int] = mapped_column(Integer)
    codec: Mapped[str] = mapped_column(Text)
    blob: Mapped[bytes] = mapped_column(LargeBinary)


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


def to_entry(row: AuditLogRow) -> AuditEntry:
    """Rebuild the full entry that ``row`` was made from; the reverse of :func:`to_row`.

    Args:
        row: A persisted ``audit_log`` row.

    Returns:
        The validated entry, ``detail`` included; ``inserted_at`` is not part of it.

    Raises:
        StoreError: The row does not hold a valid entry. The message names no field value.
    """
    fields: dict[str, Any] = {
        name: getattr(row, name) for name in AuditEntry.model_fields if name not in _JSON_COLUMNS
    }
    try:
        payload = json.loads(row.payload)
        detail = None if row.detail is None else json.loads(row.detail)
        return AuditEntry.model_validate({**fields, "payload": payload, "detail": detail})
    except (ValidationError, ValueError) as err:  # json.JSONDecodeError is a ValueError
        raise StoreError(_ROW_INVALID) from err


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


def _stored_bound(moment: datetime) -> str:
    """Render a UTC bound as a stored timestamp, rounded up to a whole millisecond.

    Stored timestamps are truncated to milliseconds, so rounding a bound up keeps ``since``
    inclusive and ``until`` exclusive at sub-millisecond precision too.
    """
    truncated = moment.replace(microsecond=moment.microsecond - moment.microsecond % 1000)
    return format_timestamp(truncated if truncated == moment else truncated + _ONE_MS)


def audit_statement(criteria: AuditCriteria) -> Select[tuple[AuditLogRow]]:
    """Build the ``audit_log`` select for ``criteria``, ordered by ``timestamp, id``.

    Args:
        criteria: The filters; each unset one is left out of the ``WHERE`` clause.

    Returns:
        A select over live ``audit_log`` rows only; values are bound, never inlined.
    """
    statement = select(AuditLogRow)
    if criteria.component is not None:
        statement = statement.where(AuditLogRow.component == criteria.component.value)
    if criteria.since is not None:
        statement = statement.where(AuditLogRow.timestamp >= _stored_bound(criteria.since))
    if criteria.until is not None:
        statement = statement.where(AuditLogRow.timestamp < _stored_bound(criteria.until))
    if criteria.offer_id is not None:
        statement = statement.where(AuditLogRow.offer_id == str(criteria.offer_id))
    return statement.order_by(AuditLogRow.timestamp, AuditLogRow.id)


class StoreAuditQuery:
    """Reads live ``audit_log`` entries through a domain unit of work that never commits."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the query to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads the rows.
        """
        self._sessions = sessions

    def find(self, criteria: AuditCriteria) -> list[AuditEntry]:
        """Return every live entry matching ``criteria``, oldest first.

        Args:
            criteria: The filters to apply.

        Returns:
            The full entries, ``detail`` included, ordered by timestamp, then id.

        Raises:
            StoreKeyRejected: The key does not open the database.
            StoreUnavailable: The database could not be opened or read.
            StoreError: A row does not hold a valid entry, or the read failed otherwise.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                rows = list(uow.session.scalars(audit_statement(criteria)))
                return [to_entry(row) for row in rows]
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the observability ring's interfaces.
_AUDIT_SINK: Final[type[AuditSink]] = StoreAuditSink
_AUDIT_QUERY: Final[type[AuditQuery]] = StoreAuditQuery
