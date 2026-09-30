"""Bruno records that he submitted an Application (story 3.11, AD-17).

:meth:`Submission.mark_submitted` is the mark route's service, and the only caller of
:meth:`~propulse.ports.applications.ApplicationTransitionRepository.mark`: an architecture test
keeps every job, stage, Watcher and other pipeline module away from it. It resolves the Offer
and its Application, then applies ``mark_submitted`` for the frozen version Bruno pasted
through the store's one unit of work, which refuses it before a package is frozen
(``NotFrozen``), when the version sent is not the latest frozen one (``PackageChanged``) or
from any status but ``identified`` and ``package_ready`` (``IllegalTransition``), writing
nothing.

Entry: ``application.status_changed``, ``actor="bruno"``, its payload the action, the ``from``
and ``to`` statuses and the frozen ``package_version`` submitted; never any package text.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.applications import ApplicationAction, ApplicationTransition
from propulse.domain.components import Component
from propulse.domain.offers import Offer
from propulse.ports.applications import ApplicationRepository, ApplicationTransitionRepository
from propulse.ports.errors import OfferNotHydrated

STATUS_CHANGED_EVENT: Final = "application.status_changed"

type Find = Callable[[UUID | int], Offer]


class Submission:
    """Marks an Offer's Application submitted, on Bruno's explicit action only."""

    def __init__(
        self,
        find: Find,
        applications: ApplicationRepository,
        transitions: ApplicationTransitionRepository,
    ) -> None:
        """Wire the service.

        Args:
            find: One Offer by id or number; raises ``OfferNotFound``.
            applications: The Applications, one per hydrated Offer.
            transitions: Applies a named action and records it.
        """
        self._find = find
        self._applications = applications
        self._transitions = transitions

    def mark_submitted(self, ref: UUID | int, package_version: int) -> ApplicationTransition:
        """Record that Bruno submitted the frozen ``package_version`` of the Offer ``ref``.

        Args:
            ref: The Offer's id or number.
            package_version: The version the Brief showed as last copied: the one he pasted.

        Raises:
            OfferNotFound: No Offer matches ``ref``.
            OfferNotHydrated: The Offer has no Application; nothing was written.
            NotFrozen: No package of it is frozen; nothing was written.
            PackageChanged: Its latest frozen version is not ``package_version``; nothing was
                written.
            IllegalTransition: Its status does not allow the action; nothing was written.
            StoreError: The store could not be read or written; nothing was written.
        """
        offer = self._find(ref)
        application = self._applications.for_offer(offer.id)
        if application is None:
            raise OfferNotHydrated(offer.display_no)
        marked = self._transitions.mark(
            application.id, ApplicationAction.MARK_SUBMITTED, package_version
        )
        observability.emit(
            STATUS_CHANGED_EVENT,
            component=Component.API,
            actor="bruno",
            offer_id=offer.id,
            status="ok",
            payload={
                "action": marked.action.value,
                "from": marked.from_status.value,
                "to": marked.to_status.value,
                "package_version": marked.package_version,
            },
        )
        return marked
