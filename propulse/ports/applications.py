"""The Application ports: one Application per Offer (AD-28, story 3.2), and its transitions (3.11).

The pipeline creates an Offer's Application in the unit of work of its first hydration, through
:class:`propulse.ports.offers.OfferRepository`; :class:`ApplicationRepository` only reads them
back. A status changes only through :meth:`ApplicationTransitionRepository.mark`, which applies
one named action and records it append-only; only the mark route's service calls it.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.applications import Application, ApplicationAction, ApplicationTransition


class ApplicationRepository(Protocol):
    """Reads the Applications."""

    def for_offer(self, offer_id: UUID) -> Application | None:
        """The Offer's Application, or ``None`` before its first hydration.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class ApplicationTransitionRepository(Protocol):
    """Applies the named actions to the Applications and reads the transitions back."""

    def mark(
        self, application_id: UUID, action: ApplicationAction, package_version: int
    ) -> ApplicationTransition:
        """Apply ``action`` to the Application in one unit of work, and record it.

        The status is read, the transition table and the precondition (a frozen package) are
        checked, then that the latest frozen version is ``package_version`` (the one Bruno
        pasted); the status is changed only if it is still the one read, and the transition row
        naming ``package_version`` is inserted; all or nothing.

        Raises:
            NotFrozen: The Application has no frozen package; nothing was written.
            PackageChanged: The latest frozen version is not ``package_version``; nothing was
                written.
            IllegalTransition: ``action`` is not allowed from its status, a lost race included;
                nothing was written.
            StoreError: The store could not be read or written, or no such Application exists;
                nothing was written.
        """
        ...

    def submitted(self, application_id: UUID) -> ApplicationTransition | None:
        """The Application's ``mark_submitted`` transition, or ``None`` before it was marked.

        Raises:
            StoreError: The store could not be read.
        """
        ...
