"""The answers stage's attempt entries (story 3.8): field indexes, counts and codes only.

Split out of :mod:`propulse.pipeline.stages.answers`; an answer, a claim, the CV and the Offer's
text never reach an entry.
"""

from typing import Final

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.offers import Offer
from propulse.pipeline.stages.answers_gates import AnswerAttempt, answers_hash, flag_payload
from propulse.ports.errors import CostCapExceeded

CHECK_FAILED_EVENT: Final = "offer.answers_check_failed"
ATTEMPT_FAILED_EVENT: Final = "offer.answers_attempt_failed"
CLAIM_CHECK_SKIPPED_EVENT: Final = "offer.answers_claim_check_skipped"


def emit_check_failed(
    offer: Offer, gated: AnswerAttempt, this_run: str, digest: str, attempt: int
) -> None:
    """One failed attempt: field indexes, counts and rule codes; never an answer."""
    observability.emit(
        CHECK_FAILED_EVENT,
        component=Component.ANSWER_DRAFTER,
        level="warning",
        offer_id=offer.id,
        run_key=this_run,
        input_hash=digest,
        output_hash=answers_hash(gated.answers),
        status="failed",
        payload={
            "attempt": attempt,
            "missing_fields": gated.missing_indexes(),
            **flag_payload(gated.answers, gated.indexes),
            **gated.rule_counts(),
            "invented_claims": gated.invented_count,
            **gated.reason_counts(),
        },
    )


def emit_claim_check_skipped(
    offer: Offer,
    gated: AnswerAttempt,
    this_run: str,
    digest: str,
    attempt: int,
    error: Exception,
) -> None:
    """The extractor call failed: the attempt's answers stay unchecked; codes only."""
    observability.emit(
        CLAIM_CHECK_SKIPPED_EVENT,
        component=Component.ANSWER_DRAFTER,
        level="warning",
        offer_id=offer.id,
        run_key=this_run,
        input_hash=digest,
        output_hash=answers_hash(gated.answers),
        status="degraded" if isinstance(error, CostCapExceeded) else "failed",
        payload={
            "attempt": attempt,
            "answers": len(gated.answers),
            **observability.describe_error(error),
        },
    )


def emit_attempt_failed(
    offer: Offer, this_run: str, digest: str, attempt: int, error: Exception
) -> None:
    """A call failed on a retry after a complete attempt, which is kept flagged."""
    observability.emit(
        ATTEMPT_FAILED_EVENT,
        component=Component.ANSWER_DRAFTER,
        level="warning",
        offer_id=offer.id,
        run_key=this_run,
        input_hash=digest,
        status="degraded" if isinstance(error, CostCapExceeded) else "failed",
        payload={"attempt": attempt, **observability.describe_error(error)},
    )
