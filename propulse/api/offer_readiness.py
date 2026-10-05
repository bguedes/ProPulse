"""The detail's generation readiness (story 9.1), derived on the server (AD-17).

``GET /api/offers/{ref}`` carries ``generation_readiness``: whether ``Generate package`` may be
pressed, else why not, as one closed value
(:class:`~propulse.domain.offers.GenerationReadiness`). The frontend renders it and never
re-derives it. ``ready`` follows the server's own rule: the Score shown is the one
:func:`~propulse.domain.scoring.current_score` keeps, which the generate route's preconditions
also require, so the button and ``POST .../generate`` never disagree.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from propulse.api.common import report_failure
from propulse.domain.adaptation import is_hydrated
from propulse.domain.offers import Offer, OfferDTO, ReadinessFacts, generation_readiness
from propulse.ports.errors import StoreError

type CvPresent = Callable[[], bool]
"""Whether a CV is imported; may raise ``StoreError``."""
type ScoreFailed = Callable[[UUID], bool]
"""Whether the Offer's last scoring failed and it is not parked."""
READINESS_FAILED: Final = "generation_readiness_failed"


def _never_failed(offer_id: UUID) -> bool:
    return False


@dataclass(frozen=True)
class ReadinessSources:
    """What the readiness reads beyond the DTO: the CV's presence and the Scorer's failures.

    Attributes:
        cv_present: Whether a CV is imported.
        score_failed: Whether an Offer's last scoring failed, unparked; never, by default.
    """

    cv_present: CvPresent
    score_failed: ScoreFailed = _never_failed


def with_readiness(dto: OfferDTO, offer: Offer, sources: ReadinessSources) -> OfferDTO:
    """``dto`` carrying its generation readiness; as it is when the CV cannot be read.

    Args:
        dto: The Offer's DTO, as the scoring service describes it: its Score shown only when
            current for its text.
        offer: The stored Offer, for its stored hydration.
        sources: The CV's presence and the Scorer's failures.

    Returns:
        The DTO with ``generation_readiness`` set, or unchanged (``null``) when the store could
        not say whether a CV is imported, recorded by type: the button then stays as it was,
        and the server's own preconditions still decide.
    """
    try:
        has_cv = sources.cv_present()
    except StoreError as err:
        report_failure(READINESS_FAILED, err)
        return dto
    facts = ReadinessFacts(
        hidden=dto.is_hidden,
        thin=dto.insufficient_text,
        hydrated=is_hydrated(offer),
        has_cv=has_cv,
        scored=dto.score is not None,
        paused=dto.paused,
        failed=sources.score_failed(offer.id),
    )
    return dto.model_copy(update={"generation_readiness": generation_readiness(facts)})
