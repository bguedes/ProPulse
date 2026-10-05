"""The Application: Bruno's pursuit of one Offer (AD-17, AD-28; stories 3.2, 3.11).

An Offer gets exactly one Application, created by the pipeline in the unit of work of the
Offer's first hydration, in status ``identified``. :class:`ApplicationStatus` is closed: a
status outside it is refused by the model and by the store's check constraint.

An Application moves only through a named :class:`ApplicationAction`. :data:`TRANSITIONS` maps
each action to the statuses it may start from and the status it leads to, and
:func:`transition` applies it, purely: it returns the new status or raises
:class:`IllegalTransition`. Story 3.11 adds ``mark_submitted`` (``identified`` or
``package_ready`` to ``submitted_manually``), taken by Bruno alone. Story 9.3 adds
``posting_rejected`` (``identified`` or ``package_ready`` back to ``identified``), applied when
Bruno sets aside a posting confirmed automatically, so the Application's history shows it. No
route sets a status, and each transition applied is recorded as an append-only
:class:`ApplicationTransition`.
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final, NamedTuple
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ApplicationStatus(StrEnum):
    """Where an Application stands; closed."""

    IDENTIFIED = "identified"
    PACKAGE_READY = "package_ready"
    SUBMITTED_MANUALLY = "submitted_manually"
    SILENT = "silent"
    INTERVIEW = "interview"
    REJECTED = "rejected"
    OFFER_RECEIVED = "offer_received"


class ApplicationAction(StrEnum):
    """A named action that moves an Application; closed (story 3.11)."""

    MARK_SUBMITTED = "mark_submitted"
    POSTING_REJECTED = "posting_rejected"
    """Bruno set aside a posting confirmed automatically (story 9.3): back to ``identified``."""


class Transition(NamedTuple):
    """What one action does.

    Attributes:
        sources: The statuses the action may start from.
        target: The status it leads to.
    """

    sources: frozenset[ApplicationStatus]
    target: ApplicationStatus


INITIAL_STATUS: Final = ApplicationStatus.IDENTIFIED
"""The status an Application is created in."""

TRANSITIONS: Final[Mapping[ApplicationAction, Transition]] = MappingProxyType(
    {
        ApplicationAction.MARK_SUBMITTED: Transition(
            sources=frozenset({ApplicationStatus.IDENTIFIED, ApplicationStatus.PACKAGE_READY}),
            target=ApplicationStatus.SUBMITTED_MANUALLY,
        ),
        ApplicationAction.POSTING_REJECTED: Transition(
            sources=frozenset({ApplicationStatus.IDENTIFIED, ApplicationStatus.PACKAGE_READY}),
            target=ApplicationStatus.IDENTIFIED,
        ),
    }
)
"""Each named action's allowed starting statuses and its target; nothing else moves a status."""


class Application(BaseModel):
    """A stored Application.

    Attributes:
        id: Its UUIDv7.
        offer_id: The Offer it pursues; one Application per Offer.
        status: Where it stands.
        created_at: When it was created; UTC ISO-8601 with a trailing ``Z``, set by SQLite.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    offer_id: UUID
    status: ApplicationStatus
    created_at: str


class IllegalTransition(Exception):  # noqa: N818 - name fixed by the spec
    """The action is not allowed from the Application's current status.

    Attributes:
        current: The status the Application is in.
        action: The action refused.
    """

    def __init__(self, current: ApplicationStatus, action: ApplicationAction) -> None:
        """Build the error; the message states the current status in words."""
        if current is ApplicationStatus.SUBMITTED_MANUALLY:
            message = "it is already marked as submitted"
        else:
            message = f"it is {current.value.replace('_', ' ')}"
        super().__init__(message)
        self.current = current
        self.action = action


def transition(application: Application, action: ApplicationAction) -> ApplicationStatus:
    """The status ``action`` moves ``application`` to.

    Raises:
        IllegalTransition: ``action`` is not allowed from ``application``'s status.
    """
    rule = TRANSITIONS[action]
    if application.status not in rule.sources:
        raise IllegalTransition(application.status, action)
    return rule.target


def may_move(current: ApplicationStatus, target: ApplicationStatus) -> bool:
    """Whether some action of :data:`TRANSITIONS` moves ``current`` to ``target``."""
    return any(current in rule.sources and rule.target is target for rule in TRANSITIONS.values())


class ApplicationTransition(BaseModel):
    """One applied transition, stored append-only (story 3.11).

    Attributes:
        application_id: The Application moved.
        action: The named action applied.
        from_status: Its status before.
        to_status: Its status after.
        package_version: The frozen package version the action names; for ``mark_submitted``,
            the latest snapshot's version when it was marked.
        at: When it was applied; UTC ISO-8601 with a trailing ``Z``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    application_id: UUID
    action: ApplicationAction
    from_status: ApplicationStatus
    to_status: ApplicationStatus
    package_version: int | None = Field(default=None, ge=1)
    at: str
