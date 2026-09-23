"""Observability ring: the single structured emitter and the audit projection.

It may import only ``propulse.domain`` and ``propulse.ports``, and never an I/O library;
``sys`` and ``json`` are fine. Persistence of audit entries goes through :class:`AuditSink`,
the ring's own outbound interface, which the store adapter implements.

Components emit through ``observability.emit(...)``; the composition root calls
``observability.configure(...)`` once the store is migrated. Entries are read back through
:class:`AuditQuery`, which the store adapter also implements, and the ``audit`` command's
report, and the ``gate`` command's, are rendered and written by ``projection``.
"""

from propulse.observability.emitter import (
    configure,
    describe_error,
    emit,
    report_lost_audit_rows,
    system_clock,
)
from propulse.observability.envelope import Actor, AuditEntry, Level, format_timestamp
from propulse.observability.projection import (
    render_gate_line,
    render_json,
    render_line,
    write_gate_report,
    write_report,
)
from propulse.observability.query import AuditCriteria, AuditQuery
from propulse.observability.sink import AuditSink

__all__ = [
    "Actor",
    "AuditCriteria",
    "AuditEntry",
    "AuditQuery",
    "AuditSink",
    "Level",
    "configure",
    "describe_error",
    "emit",
    "format_timestamp",
    "render_gate_line",
    "render_json",
    "render_line",
    "report_lost_audit_rows",
    "system_clock",
    "write_gate_report",
    "write_report",
]
