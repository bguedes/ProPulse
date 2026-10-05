"""An in-memory Offer store with the real store's two deduplication keys, for unit tests.

Like the store, it upgrades a ``snippet_only`` duplicate of a hydrated add and creates one
Application per Offer at its first hydration (story 3.2); ``applications`` maps each Offer id
to it.
"""

from datetime import UTC, datetime
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import HYDRATED
from propulse.domain.applications import INITIAL_STATUS, Application
from propulse.domain.ids import uuid7
from propulse.domain.offers import (
    Hydration,
    Offer,
    OfferAddOutcome,
    OfferHydration,
    RawOffer,
    fingerprint,
)

_CREATED_AT = "2026-09-28T09:00:00.000Z"


class MemoryOffers:
    """An in-memory :class:`OfferRepository` with the store's two deduplication keys."""

    def __init__(self) -> None:
        self.offers: list[Offer] = []
        self.applications: dict[UUID, Application] = {}

    def _ensure_application(self, offer_id: UUID) -> bool:
        if offer_id in self.applications:
            return False
        self.applications[offer_id] = Application(
            id=uuid7(), offer_id=offer_id, status=INITIAL_STATUS, created_at=_CREATED_AT
        )
        return True

    def _replace(self, updated: Offer) -> None:
        self.offers = [updated if offer.id == updated.id else offer for offer in self.offers]

    def add(
        self,
        raw: RawOffer,
        *,
        hydration: Hydration,
        description: str | None,
        apply_url: str | None = None,
    ) -> OfferAddOutcome:
        key = fingerprint(raw.company, raw.title, raw.location)
        same_native = [
            offer
            for offer in self.offers
            if (offer.source, offer.native_id) == (raw.source, raw.native_id)
        ]
        same_key = [offer for offer in self.offers if offer.fingerprint == key]
        for offer in (*same_native, *same_key)[:1]:  # a native-id match wins, like the store
            if not (
                offer.hydration == "snippet_only"
                and hydration in HYDRATED
                and (description or "").strip()
            ):
                return OfferAddOutcome(offer=offer, created=False)
            done = self.hydrate(
                offer.id, description=description or "", apply_url=apply_url, hydration=hydration
            )
            assert done is not None
            return OfferAddOutcome(
                offer=done.offer,
                created=False,
                hydrated=True,
                application_created=done.application_created,
            )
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
        applied = hydration in HYDRATED and self._ensure_application(offer.id)
        return OfferAddOutcome(offer=offer, created=True, application_created=applied)

    def hydrate(
        self,
        offer_id: UUID,
        *,
        description: str,
        apply_url: str | None,
        hydration: Hydration,
        expected: Hydration | None = None,
    ) -> OfferHydration | None:
        found = self.get(offer_id)
        if found is None or (expected is not None and found.hydration != expected):
            return None
        update: dict[str, object] = {"description": description, "hydration": hydration}
        if apply_url is not None:
            update["apply_url"] = apply_url
        updated = found.model_copy(update=update)
        self._replace(updated)
        applied = self._ensure_application(offer_id)
        return OfferHydration(offer=updated, previous=found.hydration, application_created=applied)

    def revert_hydration(self, offer_id: UUID, *, description: str) -> Offer | None:
        found = self.get(offer_id)
        if found is None or found.hydration != "driven" or found.description != description:
            return None
        reverted = found.model_copy(
            update={"hydration": "snippet_only", "description": None, "apply_url": None}
        )
        self._replace(reverted)
        return reverted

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
