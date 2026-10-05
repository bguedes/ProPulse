"""What the adaptation stage reads and stores: its inputs, an adaptation or a rejection.

Stories 3.1, 3.4-3.6; the Ensemble (story 4.1) reaches them through the stage's seams.
"""

from dataclasses import dataclass
from typing import Final

from propulse.domain.adaptation import (
    Adaptation,
    AdaptInputs,
    GatedAttempt,
    NewAdaptation,
    NewRejection,
    Rejection,
    is_hydrated,
)
from propulse.domain.claims import required_fingerprints
from propulse.domain.inputs import InputVersion
from propulse.domain.keywords import required_keywords
from propulse.domain.offers import Offer
from propulse.domain.scoring import current_score
from propulse.ports.adaptation import AdaptationRepository, RejectionRepository
from propulse.ports.errors import NoCvImported, OfferNotHydrated, OfferNotScored
from propulse.ports.inputs import InputsRepository
from propulse.ports.scoring import ScoreRepository

NO_CV: Final = "no CV is imported yet: run `uv run python -m companion cv import`"


@dataclass(frozen=True)
class KeptClean:
    """A flagged attempt left unstored: a clean adaptation under its cache key stays current.

    Attributes:
        current: The clean adaptation that stays current.
    """

    current: Adaptation


def reusable(adaptation: Adaptation, *, reuse_adopted: bool = False) -> bool:
    """Whether ``adaptation`` stays current: clean, a winner while the Ensemble is on, or chosen.

    Story 4.3b. The one predicate behind both the cache hit and :func:`store_gated`'s refusal
    to store a flagged result over it. The Judge scored a winner's keyword recall, so its
    keyword flags do not call for a re-run; with the Ensemble off, a winner is treated as any
    flagged row. A candidate Bruno chose (story 4.5: over the Judge's winner, or without one)
    is human-authored state (AD-23): it always stays current, whatever ``PROPULSE_ENSEMBLE``
    says, until a forced run.
    """
    return not adaptation.flagged or adaptation.chosen or (reuse_adopted and adaptation.adopted)


def read_inputs(offer: Offer, scores: ScoreRepository, inputs: InputsRepository) -> AdaptInputs:
    """A run's inputs, once every precondition holds; nothing is emitted.

    Args:
        offer: The Offer.
        scores: The Scores, for the Offer's ``target_language`` and matched keywords.
        inputs: The versioned CV inputs and the claims' ``required`` flags.

    Returns:
        The Offer's text and ``target_language``, the current CV, its required claims and the
        Offer's required keywords.

    Raises:
        OfferNotHydrated: The Offer's full text is missing.
        OfferNotScored: The Offer has no Score current for its text.
        NoCvImported: No CV is imported.
        StoreError: The Score, the CV or the claims' flags could not be read.
    """
    if not is_hydrated(offer):
        raise OfferNotHydrated(offer.display_no)
    # Story 9.1: a Score that judged another text (before a hydration) is not current, by the
    # same rule the detail and its generation readiness use.
    score = current_score(offer, scores.current([offer.id]).get(offer.id))
    if score is None:
        raise OfferNotScored(offer.display_no)
    cv: InputVersion | None = inputs.current()
    if cv is None:
        raise NoCvImported(NO_CV)
    required = required_fingerprints(cv.claim_set, inputs.requirements())
    return AdaptInputs.of(
        offer,
        target_language=score.target_language,
        cv=cv,
        required_claims=required,
        keywords=required_keywords(score.matched, cv.cv_document, score.target_language),
    )


def new_adaptation(
    offer: Offer,
    inputs: AdaptInputs,
    gated: GatedAttempt,
    run_key: str,
    cache_key: str,
    prompt_version: str,
) -> NewAdaptation:
    """The adaptation of a usable attempt, with its tone violations and missing keywords.

    Args:
        offer: The Offer.
        inputs: The run's inputs.
        gated: The attempt that passed both blocking gates.
        run_key: The run's key, forced or not.
        cache_key: The key a run on these inputs uses before any force.
        prompt_version: The short hash of the adapter's prompt.

    Returns:
        The row to add.
    """
    return NewAdaptation(
        run_key=run_key,
        cache_key=cache_key,
        offer_id=offer.id,
        cv_document=gated.output,
        target_language=inputs.target_language,
        cv_version=inputs.cv_version,
        prompt_version=prompt_version,
        tone_violations=gated.tone.violations,
        missing_keywords=gated.missing,
    )


def new_rejection(
    offer: Offer,
    inputs: AdaptInputs,
    gated: GatedAttempt,
    run_key: str,
    cache_key: str,
    prompt_version: str,
) -> NewRejection:
    """The rejection of an attempt that failed a blocking gate: its CV, findings and language.

    Args:
        offer: The Offer.
        inputs: The run's inputs.
        gated: The last attempt, which failed the claim or the language gate.
        run_key: The run's key, forced or not.
        cache_key: The key a run on these inputs uses before any force.
        prompt_version: The short hash of the adapter's prompt.

    Returns:
        The row to add.
    """
    return NewRejection(
        run_key=run_key,
        cache_key=cache_key,
        offer_id=offer.id,
        cv_document=gated.output,
        findings=gated.verdict.fabrications,
        drops=gated.verdict.drops,
        target_language=inputs.target_language,
        cv_version=inputs.cv_version,
        prompt_version=prompt_version,
        detected_language=gated.detected,
    )


def store_gated(
    adaptations: AdaptationRepository,
    rejections: RejectionRepository,
    offer: Offer,
    inputs: AdaptInputs,
    gated: GatedAttempt,
    this_run: str,
    cache_key: str,
    prompt_version: str,
    *,
    reuse_adopted: bool = False,
) -> Adaptation | Rejection | KeptClean:
    """Store ``gated``, never a flagged adaptation over a :func:`reusable` one under ``cache_key``.

    Args:
        adaptations: The append-only adaptations.
        rejections: The append-only rejections.
        offer: The Offer.
        inputs: The run's inputs.
        gated: The attempt to store.
        this_run: The run's key, fresh for this run.
        cache_key: The key a run on these inputs uses before any force.
        prompt_version: The short hash of the adapter's prompt.
        reuse_adopted: Whether the Ensemble is on, so an adopted winner counts as reusable.

    Returns:
        The stored rejection when ``gated`` failed a blocking gate; :class:`KeptClean`, nothing
        stored, when it is flagged and a reusable adaptation is current under ``cache_key``; else
        the stored adaptation, its flags kept.

    Raises:
        StoreError: A row could not be read or written.
    """
    if not gated.usable:
        return rejections.add(
            new_rejection(offer, inputs, gated, this_run, cache_key, prompt_version)
        )
    if gated.flagged:
        current = adaptations.latest_cached(cache_key)
        if current is not None and reusable(current, reuse_adopted=reuse_adopted):
            return KeptClean(current)
    return adaptations.add(
        new_adaptation(offer, inputs, gated, this_run, cache_key, prompt_version)
    )
