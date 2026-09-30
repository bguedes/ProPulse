"""The package snapshot port (story 3.10A, AD-28): the frozen packages, append-only.

One row per package version of an Application, never changed or deleted. A row is committed
only once the version's files are in place: :meth:`PackageSnapshotRepository.add` runs
``before_commit`` (the exporter's ``place``) after the row is inserted and before it commits, so
a failed rename rolls the row back.
"""

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from propulse.domain.packages import NewPackageSnapshot, PackageSnapshot


def nothing() -> None:
    """The default ``before_commit``: nothing to do."""


class PackageSnapshotRepository(Protocol):
    """The frozen packages: one row per Application and version, never changed."""

    def add(
        self, snapshot: NewPackageSnapshot, *, before_commit: Callable[[], None] = nothing
    ) -> PackageSnapshot:
        """Append ``snapshot``, dated now, calling ``before_commit`` before committing it.

        Raises:
            PackageVersionTaken: The Application already holds this version; nothing was
                written, and ``before_commit`` was not called.
            StoreError: The row could not be written; nothing was, and ``before_commit`` was
                not called.
            Exception: Whatever ``before_commit`` raised; the row was rolled back.
        """
        ...

    def latest(self, application_id: UUID) -> PackageSnapshot | None:
        """The Application's highest version, or ``None`` before its first copy.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def latest_for_offer(self, offer_id: UUID) -> PackageSnapshot | None:
        """The highest version of the Offer's current Application, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...
