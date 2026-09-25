"""An in-memory Offer store with the real store's two deduplication keys, for unit tests."""

from datetime import UTC, datetime
from uuid import UUID

from propulse import observability
from propulse.domain.ids import uuid7
from propulse.domain.offers import (
    Hydration,
    Offer,
    OfferAddOutcome,
    RawOffer,
    fingerprint,
)


class MemoryOffers:
    """An in-memory :class:`OfferRepository` with the store's two deduplication keys."""

    def __init__(self) -> None:
        self.offers: list[Offer] = []

    def add(
        self, raw: RawOffer, *, hydration: Hydration, description: str | None
    ) -> OfferAddOutcome:
        key = fingerprint(raw.company, raw.title, raw.location)
        same_native = [
            offer
            for offer in self.offers
            if (offer.source, offer.native_id) == (raw.source, raw.native_id)
        ]
        same_key = [offer for offer in self.offers if offer.fingerprint == key]
        for offer in (*same_native, *same_key)[:1]:  # a native-id match wins, like the store
            return OfferAddOutcome(offer=offer, created=False)
        offer = Offer(
            **raw.model_dump(),
            id=uuid7(),
            display_no=len(self.offers) + 1,
            fingerprint=key,
            hydration=hydration,
            description=description,
            first_seen_at=observability.format_timestamp(datetime(2026, 9, 24, tzinfo=UTC)),
        )
        self.offers.append(offer)
        return OfferAddOutcome(offer=offer, created=True)

    def get(self, offer_id: UUID) -> Offer | None:
        return next((offer for offer in self.offers if offer.id == offer_id), None)

    def get_by_display_no(self, display_no: int) -> Offer | None:
        return next((offer for offer in self.offers if offer.display_no == display_no), None)

    def list(self) -> list[Offer]:
        return sorted(self.offers, key=lambda offer: -offer.display_no)

    def set_dream(self, offer_id: UUID, is_dream: bool) -> tuple[Offer, bool] | None:
        for index, offer in enumerate(self.offers):
            if offer.id == offer_id:
                updated = offer.model_copy(update={"is_dream": is_dream})
                self.offers[index] = updated
                return updated, offer.is_dream != is_dream
        return None
