"""The board probes, Bruno's registry declarations and the probe's state (story 8.6a, ADR-0010).

A probe is one public board tried for a digest company the registry does not declare; a
``proposed`` probe is a proposal. A declaration is one decision of Bruno's: an entry accepted,
a proposal rejected, an accepted entry revoked, a company excluded from the search. A back-off
is a public ATS API host that asked to be left alone; a run row says when the probe last ran.
An entry's sitemaps are the ``Sitemap:`` lines its host's ``robots.txt`` listed, recorded on
the first contact after Bruno accepted it from a pasted URL (story 8.6b).
Rows are never updated; negative probes past their retry window are the one compaction.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.registry_proposals import (
    Declaration,
    HostBackoff,
    NewDeclaration,
    NewProbe,
    StoredProbe,
)


class EmployerRegistryRepository(Protocol):
    """Appends probes, declarations, back-offs and runs, and reads them back."""

    def add_probe(self, probe: NewProbe) -> StoredProbe:
        """Append ``probe``.

        Raises:
            StoreError: Nothing was written.
        """
        ...

    def probes(self) -> list[StoredProbe]:
        """Every probe, oldest first.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def probe(self, probe_id: UUID) -> StoredProbe | None:
        """One probe by id, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def add_declaration(self, declaration: NewDeclaration) -> Declaration:
        """Append ``declaration``.

        Raises:
            StoreError: Nothing was written.
        """
        ...

    def declarations(self) -> list[Declaration]:
        """Every declaration, oldest first.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def add_backoff(self, backoff: HostBackoff) -> None:
        """Append a host's back-off.

        Raises:
            StoreError: Nothing was written.
        """
        ...

    def backoffs(self) -> dict[str, str]:
        """Each host's latest back-off, until when (a store timestamp), by host.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def start_run(self, run_key: str) -> str:
        """Record a probe run as started now; answer when (a store timestamp).

        Raises:
            StoreError: Nothing was written.
        """
        ...

    def last_run_at(self) -> str | None:
        """When the latest probe run started, or ``None`` before the first.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def add_entry_sitemaps(self, entry_id: UUID, host: str, sitemaps: tuple[str, ...]) -> None:
        """Record the ``Sitemap:`` URLs the accepted entry ``entry_id`` found on ``host`` (8.6b).

        Raises:
            StoreError: Nothing was written (an ``entry_id`` naming no accepted entry included).
        """
        ...

    def entry_sitemaps(self) -> dict[UUID, tuple[str, ...]]:
        """Each active accepted entry's latest sitemaps naming its host, by its ``accepted`` id.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def registry_state(self) -> tuple[list[Declaration], dict[UUID, tuple[str, ...]]]:
        """Every declaration and :meth:`entry_sitemaps`, read in one session.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def compact_negative_probes(self) -> int:
        """Delete the ``not_found`` and ``unreachable`` probes past their retry window.

        Returns:
            How many were deleted.

        Raises:
            StoreError: Nothing was deleted.
        """
        ...
