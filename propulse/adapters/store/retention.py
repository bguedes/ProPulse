"""Rolling 90-day retention of ``audit_log`` (FR-9b), run once per boot, after migrations.

:func:`compact_audit_log` moves every live row older than the cutoff into one new
``audit_archive`` row, in a single domain unit of work: the archive is inserted, then exactly
the archived rows are deleted, then both are committed together, or neither is.

The cutoff is :data:`RETENTION_CUTOFF_SQL`, evaluated by SQLite: the same expression the
``audit_log`` delete trigger uses. SQLite's ``now`` only moves forward between the select and
the delete, so every selected row is still deletable when the delete runs.

The archive holds the full rows, every column, as JSONL in ``timestamp, id`` order, compressed
with zlib. It sits in the encrypted database, like the log itself. There is no scheduler.
"""

import json
import zlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Final, NamedTuple

from sqlalchemy import ColumnClause, String, delete, literal_column, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from propulse.adapters.store.append_only import RETENTION_CUTOFF_SQL
from propulse.adapters.store.audit_log import AuditArchiveRow, AuditLogRow
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable

CODEC: Final = "zlib+jsonl"
COMPRESSION_LEVEL: Final = 9
DELETE_BATCH: Final = 500
"""Ids per ``DELETE ... WHERE id IN (...)``, well under SQLite's bound-parameter limit."""

_COLUMNS: Final = tuple(column.key for column in AuditLogRow.__table__.columns)
_SEPARATORS: Final = (",", ":")
_FAILED: Final = "the store failed to compact the audit log"
_DELETE_MISMATCH: Final = "the audit log compaction deleted a different number of rows"
_UNKNOWN_CODEC: Final = "the audit archive uses an unsupported codec"


class Compaction(NamedTuple):
    """What one retention pass archived.

    Attributes:
        row_count: How many ``audit_log`` rows were archived and deleted; 0 when none.
        archive_id: The new ``audit_archive`` row's id, or ``None`` when nothing was written.
    """

    row_count: int
    archive_id: str | None


NOTHING_ARCHIVED: Final = Compaction(0, None)


def encode_rows(rows: Sequence[AuditLogRow]) -> bytes:
    """Serialise ``rows`` as JSONL, one full row per line, and compress the result.

    Args:
        rows: The rows to archive, already in ``timestamp, id`` order.

    Returns:
        The zlib-compressed, ASCII-only JSONL text, each line ending with a newline.
    """
    lines = (
        json.dumps(_as_record(row), ensure_ascii=True, separators=_SEPARATORS) + "\n"
        for row in rows
    )
    return zlib.compress("".join(lines).encode("ascii"), COMPRESSION_LEVEL)


def decode_blob(blob: bytes, codec: str) -> list[dict[str, Any]]:
    """Unpack an archive blob into its rows; the reverse of :func:`encode_rows`.

    Only tests and the future Epic 5 viewer read archives; the ``audit`` command never does.

    Args:
        blob: An ``audit_archive.blob``.
        codec: The archive row's ``codec``; only ``zlib+jsonl`` is understood.

    Returns:
        One mapping per archived row, column name to stored value.

    Raises:
        StoreError: ``codec`` is not ``zlib+jsonl``.
    """
    if codec != CODEC:
        raise StoreError(_UNKNOWN_CODEC)
    text = zlib.decompress(blob).decode("ascii")
    return [json.loads(line) for line in text.splitlines()]


def _as_record(row: AuditLogRow) -> dict[str, Any]:
    """Every column of ``row`` exactly as stored, ``payload`` and ``detail`` as their JSON text."""
    return {name: getattr(row, name) for name in _COLUMNS}


def _archive_of(rows: Sequence[AuditLogRow], cutoff: str) -> AuditArchiveRow:
    """Build the one archive row holding ``rows``, selected before ``cutoff``."""
    inserted = [row.inserted_at for row in rows]
    return AuditArchiveRow(
        id=str(uuid7()),
        archived_at=format_timestamp(datetime.now(UTC)),
        first_timestamp=rows[0].timestamp,
        last_timestamp=rows[-1].timestamp,
        first_inserted_at=min(inserted),
        last_inserted_at=max(inserted),
        cutoff=cutoff,
        row_count=len(rows),
        codec=CODEC,
        blob=encode_rows(rows),
    )


def compact_audit_log(sessions: StoreSessions) -> Compaction:
    """Archive then delete every ``audit_log`` row older than the 90-day cutoff, atomically.

    Args:
        sessions: The store's sessions; the domain unit of work does the whole move.

    Returns:
        The archived row count and the archive's id; :data:`NOTHING_ARCHIVED` when no row
        was old enough, in which case nothing was written.

    Raises:
        StoreUnavailable: The database could not be read or written; nothing was changed.
        StoreError: Any other failure; nothing was changed.
    """
    try:
        with sessions.unit_of_work() as uow:
            session = uow.session
            cutoff_sql: ColumnClause[str] = literal_column(RETENTION_CUTOFF_SQL, String)
            selected = session.execute(
                select(AuditLogRow, cutoff_sql)  # one statement: one SQLite `now`
                .where(AuditLogRow.inserted_at < cutoff_sql)
                .order_by(AuditLogRow.timestamp, AuditLogRow.id)
            ).all()
            if not selected:
                return NOTHING_ARCHIVED
            old = [row for row, _ in selected]
            archive = _archive_of(old, str(selected[0][1]))
            session.add(archive)
            session.flush()
            ids = [row.id for row in old]
            deleted = 0
            for start in range(0, len(ids), DELETE_BATCH):
                result = session.execute(
                    delete(AuditLogRow)
                    .where(AuditLogRow.id.in_(ids[start : start + DELETE_BATCH]))
                    .execution_options(synchronize_session=False)
                )
                deleted += result.rowcount  # type: ignore[attr-defined]
            if deleted != len(ids):
                raise StoreError(_DELETE_MISMATCH)
            uow.commit()
            return Compaction(len(ids), archive.id)
    except StoreError:
        raise
    except OperationalError as err:
        raise StoreUnavailable(_FAILED) from err
    except SQLAlchemyError as err:
        raise StoreError(_FAILED) from err
