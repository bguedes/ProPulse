"""What the API asks of scoring: the default queue, one Offer's DTO, scoring now, the criteria.

Every server-computed field (the Score, its band, ``is_aging``, the target language) is
computed here, from the store and the domain rules; a client derives none of them (AD-17).
Criteria are validated here and stored as a new version; storing them queues every Offer that
is unscored or stale.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Final

from pydantic import ValidationError

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.offers import Offer, OfferDTO
from propulse.domain.scoring import (
    Criteria,
    CriteriaVersion,
    OfferScore,
    default_queue,
    describe,
    rank,
)
from propulse.pipeline.results import StageResult
from propulse.ports.errors import CriteriaInvalid, CriteriaMissing
from propulse.ports.offers import OfferRepository
from propulse.ports.scoring import CriteriaRepository, ScoreRepository

CRITERIA_SET_EVENT: Final = "criteria.set"
WHOLE: Final = "criteria"

type Scorer = Callable[..., StageResult[OfferScore]]
type Clock = Callable[[], datetime]


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _nothing() -> None:
    return None


def parse_criteria(raw: object) -> Criteria:
    """Validate ``raw`` into :class:`Criteria`.

    Raises:
        CriteriaInvalid: ``raw`` is not an object, or a field is unknown, missing or invalid;
            the message names the first offending field and never echoes its value.
    """
    if not isinstance(raw, Mapping):
        raise CriteriaInvalid(WHOLE, "must be a table of fields")
    try:
        return Criteria.model_validate(dict(raw))
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        location = first.get("loc", ())
        field = str(location[0]) if location else WHOLE
        kind = first.get("type", "")
        reasons = {"extra_forbidden": "is not a criteria field", "missing": "is required"}
        reason = reasons.get(kind, str(first.get("msg", "is not valid")))
        raise CriteriaInvalid(field, reason) from None


class OfferScoring:
    """Reads Offers with their Scores, scores on demand, and keeps the criteria."""

    def __init__(
        self,
        offers: OfferRepository,
        scores: ScoreRepository,
        criteria: CriteriaRepository,
        score: Scorer,
        *,
        threshold: int,
        clock: Clock = _system_clock,
        on_criteria: Callable[[], None] = _nothing,
    ) -> None:
        """Wire the service.

        Args:
            offers: The Offer store.
            scores: The Scores.
            criteria: Bruno's criteria.
            score: Scores one Offer: the stage's ``run(offer, force=...)``.
            threshold: The Score below which an Offer leaves the default queue.
            clock: The current UTC time, for ``is_aging``.
            on_criteria: Called once new criteria are stored; the worker queues the unscored
                or stale Offers.
        """
        self._offers = offers
        self._scores = scores
        self._criteria = criteria
        self._score = score
        self._threshold = threshold
        self._clock = clock
        self._on_criteria = on_criteria

    def describe(self, offer: Offer) -> OfferDTO:
        """``offer`` with its current Score and ``is_aging``.

        Raises:
            StoreError: The Scores could not be read.
        """
        current = self._scores.current([offer.id]).get(offer.id)
        return describe(offer, now=self._clock(), score=current)

    def queue(self, *, include_all: bool = False) -> tuple[list[OfferDTO], int]:
        """The default queue: unscored Offers and those at or above the threshold, by Score.

        An Offer whose Score requires a language outside the current criteria's working
        languages is left out whatever its Score.

        Args:
            include_all: Every Offer, those left out included.

        Returns:
            The Offers, and how many the default queue left out (0 with ``include_all``).

        Raises:
            StoreError: The store could not be read.
        """
        offers = self._offers.list()
        current = self._scores.current(offer.id for offer in offers)
        now = self._clock()
        pairs = [
            (describe(offer, now=now, score=current.get(offer.id)), current.get(offer.id))
            for offer in offers
        ]
        if include_all:
            return rank([dto for dto, _ in pairs]), 0
        criteria = self._criteria.current()
        languages = None if criteria is None else criteria.criteria.working_languages
        kept = default_queue(pairs, self._threshold, languages)
        return kept, len(pairs) - len(kept)

    def score(
        self, offer: Offer, *, force: bool = False
    ) -> tuple[StageResult[OfferScore], OfferDTO]:
        """Score ``offer`` now, then describe it.

        Raises:
            CriteriaMissing: No criteria are stored.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        result = self._score(offer, force=force)
        return result, self.describe(offer)

    def current_criteria(self) -> CriteriaVersion:
        """The current criteria.

        Raises:
            CriteriaMissing: None are stored.
            StoreError: The store could not be read.
        """
        found = self._criteria.current()
        if found is None:
            raise CriteriaMissing
        return found

    def set_criteria(self, raw: object) -> CriteriaVersion:
        """Validate ``raw`` and store it as a new version, then queue the unscored or stale Offers.

        Raises:
            CriteriaInvalid: ``raw`` is not valid; nothing was stored.
            StoreError: The version could not be written.
        """
        version = self._criteria.add(parse_criteria(raw))
        observability.emit(
            CRITERIA_SET_EVENT,
            component=Component.API,
            actor="bruno",
            status="created",
            payload={"version": version.version},
        )
        self._on_criteria()
        return version
