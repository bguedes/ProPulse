"""The Application: Bruno's pursuit of one Offer (AD-17, AD-28; story 3.2).

An Offer gets exactly one Application, created by the pipeline in the unit of work of the
Offer's first hydration, in status ``identified``. :class:`ApplicationStatus` is closed: a
status outside it is refused by the model and by the store's check constraint.

Later stories move an Application through named actions; :data:`TRANSITIONS` holds them and is
empty by design today, since creation is the only change 3.2 makes. No route sets a status.
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ApplicationStatus(StrEnum):
    """Where an Application stands; closed."""

    IDENTIFIED = "identified"
    PACKAGE_READY = "package_ready"
    SUBMITTED_MANUALLY = "submitted_manually"
    SILENT = "silent"
    INTERVIEW = "interview"
    REJECTED = "rejected"
    OFFER_RECEIVED = "offer_received"


INITIAL_STATUS: Final = ApplicationStatus.IDENTIFIED
"""The status an Application is created in."""

TRANSITIONS: Final[Mapping[ApplicationStatus, frozenset[ApplicationStatus]]] = MappingProxyType({})
"""The statuses each status may move to, by a named action; empty until later stories add them."""


def may_move(current: ApplicationStatus, target: ApplicationStatus) -> bool:
    """Whether :data:`TRANSITIONS` lets an Application move from ``current`` to ``target``."""
    return target in TRANSITIONS.get(current, frozenset())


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
