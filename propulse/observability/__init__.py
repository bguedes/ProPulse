"""Observability ring: the single structured emitter and the audit projection.

It may import only ``propulse.domain`` and ``propulse.ports``, and never an I/O library;
``sys`` and ``json`` are fine. Persistence of audit entries goes through :class:`AuditSink`,
the ring's own outbound interface, which the store adapter implements.

Components emit through ``observability.emit(...)``; the composition root calls
``observability.configure(...)`` once the store is migrated.
"""

from propulse.observability.emitter import (
    configure,
    describe_error,
    emit,
    report_lost_audit_rows,
    system_clock,
)
from propulse.observability.envelope import Actor, AuditEntry, Level, format_timestamp
from propulse.observability.sink import AuditSink

__all__ = [
    "Actor",
    "AuditEntry",
    "AuditSink",
    "Level",
    "configure",
    "describe_error",
    "emit",
    "format_timestamp",
    "report_lost_audit_rows",
    "system_clock",
]
