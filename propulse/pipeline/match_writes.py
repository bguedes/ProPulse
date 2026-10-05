"""The clear match's reads and its fallback writes (story 9.3), split out of ``posting_match``.

:func:`standing_auto_matches` says which ``driven`` Offers hold a posting confirmed
automatically that still stands. It is read from the Offer's latest decision alone: that
decision is the ``system`` confirmation with reason ``clear_match``, the read it named is the
latest ``ok`` read of its candidate, and the Offer still holds that read's text. The attempt
is found by the decision's run key, so a later attempt (a registry edit, a new resolution
version) never hides it.

:class:`SeparateMatchWrites` is the
:class:`~propulse.ports.posting_matches.MatchHydrationRepository` used when no store writes
both at once (the memory stores of the tests): the text, then the decision, each guarded by a
compare-and-set, and a failed decision compensated by undoing the text it followed. It records
no Application transition: only the store's unit does.
"""

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final
from uuid import UUID

from propulse.domain.offers import Hydration, Offer, OfferHydration
from propulse.domain.posting_match import (
    NewMatchDecision,
    Proposal,
    Reverted,
    auto_confirmation,
)
from propulse.domain.postings import StoredPostingRead
from propulse.ports.offers import MatchOfferRepository
from propulse.ports.posting_matches import MatchHydrationRepository, PostingMatchRepository
from propulse.ports.postings import PostingReadRepository
from propulse.ports.resolution import ResolutionRepository

SNIPPET_ONLY: Final[Hydration] = "snippet_only"
DRIVEN: Final[Hydration] = "driven"


def standing_auto_matches(
    offers: Iterable[Offer],
    decisions: PostingMatchRepository,
    resolutions: ResolutionRepository,
    reads: PostingReadRepository,
) -> Mapping[UUID, Proposal]:
    """Each ``driven`` Offer's standing clear match: the confirmed candidate and its read.

    Raises:
        StoreError: The store could not be read.
    """
    driven = {offer.id: offer for offer in offers if offer.hydration == DRIVEN}
    if not driven:
        return MappingProxyType({})
    confirmed = {
        offer_id: decision
        for offer_id, made in decisions.for_offers(tuple(driven)).items()
        if (decision := auto_confirmation(made)) is not None
    }
    if not confirmed:
        return MappingProxyType({})
    attempts = resolutions.by_run_keys({decision.run_key for decision in confirmed.values()})
    latest: dict[tuple[UUID, str, int], StoredPostingRead] = {}
    for stored in reads.ok_for_offers(tuple(confirmed)):  # oldest first: the last one wins
        latest[(stored.offer_id, stored.run_key, stored.rank)] = stored
    found: dict[UUID, Proposal] = {}
    for offer_id, decision in confirmed.items():
        attempt = attempts.get(decision.run_key)
        read = latest.get((offer_id, decision.run_key, decision.rank))
        if attempt is None or read is None or read.read.url != decision.url:
            continue
        candidate = next((c for c in attempt.candidates if c.rank == decision.rank), None)
        if candidate is not None and read.read.description == driven[offer_id].description:
            found[offer_id] = Proposal(attempt, candidate, read)
    return MappingProxyType(found)


class SeparateMatchWrites:
    """The text and the decision written one after the other, a failure compensated."""

    def __init__(self, offers: MatchOfferRepository, decisions: PostingMatchRepository) -> None:
        """Wire the two stores."""
        self._offers = offers
        self._decisions = decisions

    def confirm(
        self, decision: NewMatchDecision, *, description: str, apply_url: str
    ) -> OfferHydration | None:
        """See the port; a decision that cannot be stored undoes the text."""
        outcome = self._offers.hydrate(
            decision.offer_id,
            description=description,
            apply_url=apply_url,
            hydration=DRIVEN,
            expected=SNIPPET_ONLY,
        )
        if outcome is None:
            return None
        try:
            self._decisions.add(decision)
        except Exception:
            self._offers.revert_hydration(decision.offer_id, description=description)
            raise
        return outcome

    def revert(self, decision: NewMatchDecision, *, description: str) -> Reverted | None:
        """See the port; a decision that cannot be stored puts the text back."""
        before = self._offers.get(decision.offer_id)
        reverted = self._offers.revert_hydration(decision.offer_id, description=description)
        if reverted is None or before is None:
            return None
        try:
            self._decisions.add(decision)
        except Exception:
            self._offers.hydrate(
                decision.offer_id,
                description=description,
                apply_url=before.apply_url,
                hydration=DRIVEN,
                expected=SNIPPET_ONLY,
            )
            raise
        return Reverted(offer=reverted, application_status=None)


# mypy --strict checks here that the fallback satisfies the port.
_MATCH_HYDRATIONS_PORT: Final[type[MatchHydrationRepository]] = SeparateMatchWrites
