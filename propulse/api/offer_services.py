"""What the Offer routes need from the services the composition root injects.

Split out of :mod:`propulse.api.offers`, which re-exports them; each Protocol names the pipeline
class that has it, so this ring never imports an adapter.
"""

from collections.abc import Iterable
from typing import Protocol
from uuid import UUID

from propulse.api.answers import AnswerEdits
from propulse.domain.answers import AnswerView
from propulse.domain.ats import AtsTarget
from propulse.domain.jobs import OfferJob
from propulse.domain.offers import (
    AutoMatch,
    Offer,
    OfferAddOutcome,
    OfferDTO,
    OfferHydration,
    PostingMatch,
)
from propulse.domain.scoring import OfferScore
from propulse.pipeline.field_lists import ResolvedList
from propulse.pipeline.prefill import PrefillState
from propulse.pipeline.results import ScoreResult


class OfferService(Protocol):
    """What the endpoints need; ``propulse.pipeline.manual_offer.ManualOfferService`` has it."""

    def add(
        self, *, url: str, title: str, company: str, location: str | None, text: str
    ) -> OfferAddOutcome:
        """Validate and store a manual Offer, or return the one it duplicates."""
        ...

    def get(self, ref: UUID | int) -> Offer:
        """One Offer by id or number."""
        ...

    def list(self) -> list[Offer]:
        """Every Offer, newest number first."""
        ...

    def set_dream(self, ref: UUID | int, is_dream: bool) -> Offer:
        """File the Offer as a dream role, or take it out; answer it as stored."""
        ...

    def hydrate(
        self, ref: UUID | int, *, text: str | None, apply_url: str | None
    ) -> OfferHydration:
        """Store the pasted text, and the apply URL when given, against the Offer.

        Blank or absent text with an apply URL reads the posting at that URL (story 8.4c).
        """
        ...


class FieldValues(Protocol):
    """Fills a field list from the confirmed CV; ``pipeline.field_list.FieldListValues`` has it."""

    def fill(self, offer_id: UUID, target: AtsTarget) -> AtsTarget:
        """``target`` with each field's value from the confirmed CV; unchanged without one."""
        ...


class FieldListResolver(Protocol):
    """Resolves an Offer's field list; ``pipeline.field_lists.FieldLists`` has it (story 6.4)."""

    def resolve(self, offer: Offer) -> ResolvedList:
        """The observed list when a read of its form is stored, else the anticipated one."""
        ...


class PrefillStateReader(Protocol):
    """An Offer's pre-fill readiness and latest outcome; ``PrefillStates`` has it (6.5)."""

    def state(self, offer: Offer, target: AtsTarget) -> PrefillState:
        """Whether a pre-fill may run against the resolved ``target``, and the last one."""
        ...


class LatestJobs(Protocol):
    """The latest generation job of an Offer; ``pipeline.generation.GenerationService`` has it."""

    def latest_for_offer(self, offer_id: UUID) -> OfferJob | None:
        """The Offer's latest job, or ``None`` without one."""
        ...


class AnswerViews(AnswerEdits, Protocol):
    """The drafted answers and Bruno's edits; ``pipeline.answer_book.AnswerBook`` has them."""

    def views(
        self, offer: Offer, resolved: ResolvedList | None = None
    ) -> tuple[AnswerView, ...] | None:
        """The Offer's open questions, each draft merged with Bruno's edit."""
        ...


class PostingMatchService(Protocol):
    """The found postings; ``propulse.pipeline.posting_match.PostingMatches`` has it."""

    def proposal(self, offer: Offer) -> PostingMatch | None:
        """The posting found for ``offer`` awaiting confirmation, or ``None``; never fetches."""
        ...

    def fetched_ids(self, offers: Iterable[Offer]) -> frozenset[UUID]:
        """The ids of those Offers that are ``fetched``; never fetches."""
        ...

    def confirm(self, ref: UUID | int, read_id: UUID) -> OfferHydration:
        """Confirm the found posting ``read_id``: the Offer becomes ``driven``."""
        ...

    def reject(
        self, ref: UUID | int, read_id: UUID, *, automatic: bool = False
    ) -> PostingMatch | None:
        """Reject the found posting ``read_id``; answer the next proposal, or ``None``.

        With ``automatic``, ``read_id`` names the clear match that confirmed itself (9.3).
        """
        ...

    def auto_match(self, offer: Offer) -> AutoMatch | None:
        """The clear match confirmed automatically for ``offer``, while it stands (9.3)."""
        ...

    def auto_confirmed_ids(self, offers: Iterable[Offer]) -> frozenset[UUID]:
        """The ids of those Offers whose clear match still stands (story 9.3)."""
        ...


class OfferScoringService(Protocol):
    """What scoring offers the endpoints; ``propulse.pipeline.offer_scoring.OfferScoring``."""

    def describe(self, offer: Offer) -> OfferDTO:
        """``offer`` with its server-computed fields."""
        ...

    def queue(self, *, include_all: bool = False) -> tuple[list[OfferDTO], int]:
        """The default queue, or every Offer, and how many the queue left out."""
        ...

    def score(
        self, offer: Offer, *, force: bool = False
    ) -> tuple[ScoreResult[OfferScore], OfferDTO]:
        """Score ``offer`` now, then describe it."""
        ...
