"""The append-only trigger messages and the retention cutoff, shared by migrations and the store.

Each message is what SQLite reports when the matching trigger aborts a statement. The engine's
``handle_error`` listener recognises exactly these messages and raises
:class:`propulse.ports.errors.AuditAppendOnlyViolation`; any other error passes through.
The messages carry no SQL and no row data.

``audit_log`` comes from migration ``0002``, ``audit_archive`` from migration ``0003``.
"""

from typing import Final

UPDATE_REJECTED: Final = "audit_log is append-only: updates are rejected"
RECENT_DELETE_REJECTED: Final = (
    "audit_log is append-only: rows younger than 90 days cannot be deleted"
)
REPLACE_REJECTED: Final = "audit_log is append-only: an id is written once"

ARCHIVE_UPDATE_REJECTED: Final = "audit_archive is append-only: updates are rejected"
ARCHIVE_DELETE_REJECTED: Final = "audit_archive is append-only: deletes are rejected"
ARCHIVE_REPLACE_REJECTED: Final = "audit_archive is append-only: an id is written once"

TRIGGER_MESSAGES: Final = frozenset(
    {
        UPDATE_REJECTED,
        RECENT_DELETE_REJECTED,
        REPLACE_REJECTED,
        ARCHIVE_UPDATE_REJECTED,
        ARCHIVE_DELETE_REJECTED,
        ARCHIVE_REPLACE_REJECTED,
    }
)

RETENTION_CUTOFF_SQL: Final = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-90 days')"
"""The rolling 90-day cutoff, computed by SQLite itself.

The ``audit_log`` delete trigger lets a row go only when its ``inserted_at`` is before this
cutoff, and retention selects exactly those rows with the same expression, so the two can
never disagree.
"""
