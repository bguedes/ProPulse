"""Test doubles for the Applications' transitions (story 3.11): an in-memory transition store."""

from collections.abc import Callable
from uuid import UUID

from propulse.domain.applications import (
    Application,
    ApplicationAction,
    ApplicationTransition,
    IllegalTransition,
    transition,
)
from propulse.ports.errors import NotFrozen, PackageChanged, StoreError
from tests.fixtures.answers import TICKS
from tests.fixtures.packages import MemoryPackageSnapshots


class MemoryApplicationTransitions:
    """An in-memory :class:`ApplicationTransitionRepository` over an Offer store's Applications.

    ``applications`` is the Offer store's dict (Offer id to Application), changed in place as
    the store's row would be; ``fail_mark`` and ``fail_read`` refuse writes and reads.
    ``before_mark`` runs once, at the next mark, after the status was read: another mark
    racing this one.
    """

    def __init__(
        self, applications: dict[UUID, Application], snapshots: MemoryPackageSnapshots
    ) -> None:
        self.applications = applications
        self.snapshots = snapshots
        self.rows: list[ApplicationTransition] = []
        self.fail_mark = False
        self.fail_read = False
        self.before_mark: Callable[[], object] | None = None

    def _find(self, application_id: UUID) -> tuple[UUID, Application]:
        for offer_id, application in self.applications.items():
            if application.id == application_id:
                return offer_id, application
        raise StoreError("no such Application is stored")

    def mark(
        self, application_id: UUID, action: ApplicationAction, package_version: int
    ) -> ApplicationTransition:
        if self.fail_mark:
            raise StoreError("the store failed to record the Application transition")
        offer_id, application = self._find(application_id)
        target = transition(application, action)
        latest = self.snapshots.latest(application_id)
        if latest is None:
            raise NotFrozen
        if latest.package_version != package_version:
            raise PackageChanged(package_version, latest.package_version)
        racing, self.before_mark = self.before_mark, None
        if racing is not None:
            racing()
        _, now = self._find(application_id)
        if now.status is not application.status:  # the compare-and-set lost
            raise IllegalTransition(now.status, action)
        self.applications[offer_id] = application.model_copy(update={"status": target})
        marked = ApplicationTransition(
            application_id=application_id,
            action=action,
            from_status=application.status,
            to_status=target,
            package_version=package_version,
            at=TICKS(),
        )
        self.rows = [*self.rows, marked]
        return marked

    def submitted(self, application_id: UUID) -> ApplicationTransition | None:
        if self.fail_read:
            raise StoreError("the store failed to read the Application transitions")
        found = [
            row
            for row in self.rows
            if row.application_id == application_id
            and row.action is ApplicationAction.MARK_SUBMITTED
        ]
        return found[-1] if found else None
