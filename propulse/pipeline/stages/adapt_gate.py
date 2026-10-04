"""One candidate CV generated, and one candidate gated (AD-11, AD-26, AD-31; stories 3.4-3.6).

:func:`generate_candidate` makes one ``CV_ADAPTER`` call through the gateway and puts the
source header back verbatim. :func:`gate_candidate` makes one ``CLAIM_EXTRACTOR`` call, which
pairs every claim-bearing item of the candidate with the canonical claims it restates
(schema-constrained, extraction only), then runs the pure comparator
:func:`propulse.domain.claim_diff.diff` in both directions and the pure tone, keyword and
language gates. Both functions go through the gateway only, so the baseline retry loop and the
Ensemble (story 4.1) share them.
"""

from typing import Final

from propulse.domain.adaptation import AdaptInputs, GatedAttempt, keep_header
from propulse.domain.claim_diff import ClaimExtraction, diff
from propulse.domain.claims import derive_claims, position_employers
from propulse.domain.cv import CvDocument
from propulse.domain.keywords import missing_in_opening
from propulse.domain.language import check_cv as check_language
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.tone import check_cv
from propulse.pipeline.stages.adapt_prompts import extract_messages
from propulse.ports.llm import LLMGateway

ROLE: Final = LlmRole.CV_ADAPTER
EXTRACTOR_ROLE: Final = LlmRole.CLAIM_EXTRACTOR


def generate_candidate(
    gateway: LLMGateway,
    inputs: AdaptInputs,
    messages: list[ChatMessage],
    run_key: str,
    budget_s: float,
    *,
    role: LlmRole = ROLE,
) -> CvDocument:
    """One adapter call on ``messages``, ``CV_ADAPTER`` by default, the source header put back.

    Args:
        gateway: The one door to the models.
        inputs: The run's inputs; their CV supplies the header.
        messages: The adapter's conversation so far.
        run_key: The run key the call is recorded under.
        budget_s: The call's budget, in seconds.
        role: The adapter role whose chain answers; an Ensemble node passes its own.

    Returns:
        The candidate CV, ungated.

    Raises:
        CostCapExceeded: The cost cap refused the call.
        LlmError: The call failed.
    """
    output = gateway.complete(role, messages, CvDocument, budget_s, run_key=run_key)
    return keep_header(output, inputs.cv_document)


def gate_messages(
    extract_prompt: str, inputs: AdaptInputs, candidate: CvDocument
) -> list[ChatMessage]:
    """The extractor's messages :func:`gate_candidate` would send for ``candidate``; no call.

    Story 4.6 sizes them to project an Ensemble run's cost before it runs.
    """
    restored = keep_header(candidate, inputs.cv_document)
    return extract_messages(extract_prompt, derive_claims(inputs.cv_document), restored)


def gate_candidate(
    gateway: LLMGateway,
    extract_prompt: str,
    inputs: AdaptInputs,
    candidate: CvDocument,
    run_key: str,
    budget_s: float,
) -> GatedAttempt:
    """One extractor call, then the comparator's and the pure gates' verdicts on ``candidate``.

    Args:
        gateway: The one door to the models.
        extract_prompt: The extractor's system prompt.
        inputs: The run's inputs: the source CV, the required claims, the keywords and the
            target language.
        candidate: The candidate CV; its header is put back first (idempotent).
        run_key: The run key the extractor call is recorded under.
        budget_s: The extractor call's budget, in seconds.

    Returns:
        The candidate with its claim, tone, keyword and language verdicts.

    Raises:
        CostCapExceeded: The cost cap refused the call.
        LlmError: The call failed.
    """
    restored = keep_header(candidate, inputs.cv_document)
    canonical = derive_claims(inputs.cv_document)
    extraction = gateway.complete(
        EXTRACTOR_ROLE,
        extract_messages(extract_prompt, canonical, restored),
        ClaimExtraction,
        budget_s,
        run_key=run_key,
    )
    verdict = diff(
        canonical,
        inputs.required_claims,
        restored,
        extraction,
        employers=position_employers(inputs.cv_document),
    )
    return GatedAttempt(
        output=restored,
        verdict=verdict,
        tone=check_cv(restored),
        missing=missing_in_opening(restored, inputs.keywords),
        detected=check_language(restored, inputs.target_language),
    )
