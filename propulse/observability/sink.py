"""The audit sink interface, owned by the observability ring.

``ports`` may not import ``observability``, where :class:`AuditEntry` lives, so the ring owns
its own outbound interface; the store adapter implements it.
"""

from typing import Protocol

from propulse.observability.envelope import AuditEntry


class AuditSink(Protocol):
    """Persists audit entries."""

    def record(self, entry: AuditEntry) -> None:
        """Persist ``entry``, now or right after the open unit of work exits.

        Args:
            entry: A validated audit entry.

        Raises:
            Exception: Any failure; :func:`propulse.observability.emit` reports it on stdout
                by type name and never lets it reach the emitting component.
        """
        ...
