"""Observability ring: the single structured emitter and the audit projection.

It may import only ``propulse.domain`` and ``propulse.ports``, and never an I/O library;
``sys`` and ``json`` are fine, and ``os`` only to point the stdout descriptor at the null
device once stdout has failed. Persistence of audit entries goes through :class:`AuditSink`,
the ring's own outbound interface, which the store adapter implements.

Components emit through ``observability.emit(...)``; the composition root calls
``observability.configure(...)`` once the store is migrated. Entries are read back through
:class:`AuditQuery`, which the store adapter also implements, and the ``audit`` command's
report, and the ``gate`` command's, are rendered and written by ``projection``.
"""

from propulse.observability.emitter import (
    collecting,
    configure,
    describe_error,
    emit,
    report_lost_audit_rows,
    system_clock,
)
from propulse.observability.envelope import Actor, AuditEntry, Level, format_timestamp
from propulse.observability.projection import (
    ask_yes_no,
    render_adapted,
    render_answers_failed,
    render_claim,
    render_claims,
    render_confirm_result,
    render_cost_report,
    render_criteria,
    render_cv_summary,
    render_gate_line,
    render_hosted_lines,
    render_job_annotation,
    render_json,
    render_line,
    render_offer,
    render_offer_added,
    render_offer_hydrated,
    render_offers,
    render_scored,
    render_watcher_run,
    render_watcher_state,
    write_cost_report,
    write_cv_error,
    write_cv_lines,
    write_gate_report,
    write_hosted_routes,
    write_offer_lines,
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
    "ask_yes_no",
    "render_adapted",
    "render_answers_failed",
    "collecting",
    "configure",
    "describe_error",
    "emit",
    "format_timestamp",
    "render_claim",
    "render_claims",
    "render_confirm_result",
    "render_cost_report",
    "render_criteria",
    "render_cv_summary",
    "render_gate_line",
    "render_hosted_lines",
    "render_job_annotation",
    "render_json",
    "render_line",
    "render_offer",
    "render_offer_added",
    "render_offer_hydrated",
    "render_offers",
    "render_scored",
    "render_watcher_run",
    "render_watcher_state",
    "report_lost_audit_rows",
    "system_clock",
    "write_cost_report",
    "write_cv_error",
    "write_cv_lines",
    "write_gate_report",
    "write_hosted_routes",
    "write_offer_lines",
    "write_report",
]
