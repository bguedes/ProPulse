"""The morning list's view of overnight generation (story 9.4), derived on the server (AD-17).

Each listed Offer an automatic job generated carries ``auto_review``: ``ready_to_review`` (the
row's ``prête à relire``) or ``generation_failed`` (``génération échouée``); the list's
``meta.auto_generation`` says once why the feature is paused (``{"reason": "hosted_role",
"role": ...}`` or ``{"reason": "cost_cap_month"}``), ``null`` when it is not, and is absent from an
app wired without the feature. Reading the list
starts nothing: no job, no browser.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Final, Protocol
from uuid import UUID

from propulse.domain.auto_generation import AutoPause, AutoReview
from propulse.domain.offers import Offer, OfferDTO

AUTO_GENERATION_META: Final = "auto_generation"


class AutoReviewSource(Protocol):
    """The tags and the pause, as the composition root wires them."""

    def tags(self, offers: Sequence[Offer]) -> Mapping[UUID, AutoReview]:
        """Each tagged Offer's tag, by id; never raises."""
        ...

    def pause(self) -> AutoPause | None:
        """Why the feature is paused, or ``None``; never raises."""
        ...


def with_tags(dtos: list[OfferDTO], source: AutoReviewSource | None) -> list[OfferDTO]:
    """``dtos`` with each tagged one's ``auto_review`` set."""
    if source is None:
        return dtos
    found = source.tags(dtos)
    return [
        dto.model_copy(update={"auto_review": found[dto.id]}) if dto.id in found else dto
        for dto in dtos
    ]


def pause_meta(source: AutoReviewSource | None) -> dict[str, Any]:
    """The list's ``meta.auto_generation``: the pause, or ``null``; absent without a source."""
    if source is None:
        return {}
    pause = source.pause()
    return {AUTO_GENERATION_META: None if pause is None else pause.model_dump(exclude_none=True)}
