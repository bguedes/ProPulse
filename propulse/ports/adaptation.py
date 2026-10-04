"""The adaptation ports: the stored adaptations and rejections, and the candidate source.

One row per adaptation run, never changed. An Offer's current adaptation is its latest row.
A run whose every attempt failed the claim gate (story 3.4) is a rejection, stored apart so
that nothing reading adaptations can ever export it.

:class:`CandidateSource` is how the Ensemble (story 4.1) reaches the adaptation stage's seams
without importing the pipeline (AD-1): the composition root binds it to ``AdaptStage``. Its
``gate`` (story 4.2) runs the AD-11 gates on one candidate, so every candidate is gated before
the Judge sees it.
"""

from typing import Protocol
from uuid import UUID

from propulse.domain.adaptation import (
    Adaptation,
    AdaptInputs,
    GatedAttempt,
    NewAdaptation,
    NewRejection,
    Rejection,
)
from propulse.domain.cv import CvDocument
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer


class AdaptationRepository(Protocol):
    """One row per adaptation run, never changed."""

    def add(self, adaptation: NewAdaptation) -> Adaptation:
        """Append ``adaptation``, dated now.

        Raises:
            StoreError: The row could not be written (its run key exists, included); nothing
                was.
        """
        ...

    def latest_cached(self, cache_key: str) -> Adaptation | None:
        """The latest row whose cache key is ``cache_key``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def current(self, offer_id: UUID) -> Adaptation | None:
        """The Offer's latest row, or ``None`` before its first adaptation.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class RejectionRepository(Protocol):
    """One row per rejected adaptation run, never changed."""

    def add(self, rejection: NewRejection) -> Rejection:
        """Append ``rejection``, dated now.

        Raises:
            StoreError: The row could not be written (its run key exists, included); nothing
                was.
        """
        ...

    def latest_cached(self, cache_key: str) -> Rejection | None:
        """The latest rejection whose cache key is ``cache_key``, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...


class CandidateSource(Protocol):
    """The adaptation stage's seams an Ensemble node needs: its inputs, one call, one gate."""

    def inputs_of(self, offer: Offer) -> AdaptInputs:
        """The run's inputs, once every precondition holds; nothing is audited.

        Raises:
            OfferNotHydrated: The Offer's full text is missing.
            OfferNotScored: The Offer has no Score.
            NoCvImported: No CV is imported.
            StoreError: The Score, the CV or the claims' flags could not be read.
        """
        ...

    def generate_candidate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        this_run: str,
        *,
        role: LlmRole,
        budget_s: float | None,
    ) -> CvDocument:
        """One adapter call through the gateway as ``role``, the source header put back.

        Raises:
            CostCapExceeded: The cost cap refused the call.
            LlmError: The call failed.
        """
        ...

    def extractor_messages(self, inputs: AdaptInputs, candidate: CvDocument) -> list[ChatMessage]:
        """The messages :meth:`gate` would send for ``candidate``; nothing is called.

        Story 4.6 sizes them to project an Ensemble run's cost before it runs.
        """
        ...

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        """The AD-11 gates on ``candidate``: one extractor call, then the pure checks.

        One ``CLAIM_EXTRACTOR`` call through the gateway, recorded under ``this_run`` within
        ``budget_s`` (the source's own extractor budget when ``None``), then the comparator,
        tone, language and keyword checks, the source header put back first.

        Raises:
            CostCapExceeded: The cost cap refused the call.
            LlmError: The call failed.
        """
        ...
