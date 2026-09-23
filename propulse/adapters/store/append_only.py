"""The ``audit_log`` append-only trigger messages, shared by migration ``0002`` and the engine.

Each message is what SQLite reports when the matching trigger aborts a statement. The engine's
``handle_error`` listener recognises exactly these messages and raises
:class:`propulse.ports.errors.AuditAppendOnlyViolation`; any other error passes through.
The messages carry no SQL and no row data.
"""

from typing import Final

UPDATE_REJECTED: Final = "audit_log is append-only: updates are rejected"
RECENT_DELETE_REJECTED: Final = (
    "audit_log is append-only: rows younger than 90 days cannot be deleted"
)
REPLACE_REJECTED: Final = "audit_log is append-only: an id is written once"
TRIGGER_MESSAGES: Final = frozenset({UPDATE_REJECTED, RECENT_DELETE_REJECTED, REPLACE_REJECTED})
