"""The handed-over windows' port (story 9.6, AD-29 as amended on 2026-10-05).

The companion's existing ``status`` operation reports each window a fill handed over: the fill's
opaque reference, its host, open or closed, and when it closed. The container reads it through
this port only to ask Bruno ``Tu l'as envoyée ?``; a closing is reported, never acted on.
"""

from typing import Protocol

from propulse.domain.driver import CompanionStatus


class HandoverStatusPort(Protocol):
    """Reads the companion's ``status``: its handed-over windows; never raises."""

    def report(self) -> CompanionStatus | None:
        """The companion's status, or ``None`` when it could not be read (stopped, unreachable).

        Returns:
            The running companion's handed-over windows, newest last; ``None`` otherwise.
        """
        ...
