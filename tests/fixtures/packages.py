"""Test doubles for the frozen packages (story 3.10A): an in-memory snapshot store."""

from collections.abc import Callable
from uuid import UUID

from propulse.domain.packages import NewPackageSnapshot, PackageSnapshot
from propulse.ports.errors import PackageVersionTaken, StoreError
from propulse.ports.packages import nothing
from tests.fixtures.answers import TICKS


class MemoryPackageSnapshots:
    """An in-memory :class:`PackageSnapshotRepository`: append-only, one row per version.

    ``fail_add`` refuses the insert before ``before_commit`` runs; ``fail_read`` refuses reads.
    ``before_insert`` runs once, at the next insert, before the version is checked: another
    copy racing this one.
    """

    def __init__(self) -> None:
        self.rows: list[PackageSnapshot] = []
        self.fail_add = False
        self.fail_read = False
        self.before_insert: Callable[[], object] | None = None

    def add(
        self, snapshot: NewPackageSnapshot, *, before_commit: Callable[[], None] = nothing
    ) -> PackageSnapshot:
        racing, self.before_insert = self.before_insert, None
        if racing is not None:
            racing()
        taken = any(
            row.application_id == snapshot.application_id
            and row.package_version == snapshot.package_version
            for row in self.rows
        )
        if taken:
            raise PackageVersionTaken("another copy froze this package version first")
        if self.fail_add:
            raise StoreError("the store failed to write the package snapshot")
        stored = PackageSnapshot(**dict(snapshot), created_at=TICKS())
        before_commit()  # a failure here leaves no row: the unit of work rolls back
        self.rows = [*self.rows, stored]
        return stored

    def latest(self, application_id: UUID) -> PackageSnapshot | None:
        return self._latest([row for row in self.rows if row.application_id == application_id])

    def latest_for_offer(self, offer_id: UUID) -> PackageSnapshot | None:
        return self._latest([row for row in self.rows if row.offer_id == offer_id])

    def _latest(self, rows: list[PackageSnapshot]) -> PackageSnapshot | None:
        if self.fail_read:
            raise StoreError("the store failed to read the package snapshots")
        return max(rows, key=lambda row: row.package_version, default=None)
