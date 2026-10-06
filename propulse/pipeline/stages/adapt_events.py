"""The adaptation stage's entries, progress lines and unsuccessful results (AD-10, AD-18).

Entries carry run keys, hashes, counts and verdict, rule or language codes only; the CV, a
banned phrase and a keyword never reach an entry or stdout. Progress lines name attempt numbers
and gate codes only, never a text (stories 3.1, 3.4-3.7). A ``failed`` or ``degraded`` result is
returned after its entry, its duration read from the stage's clock before and after the entry.
"""

from collections.abc import Callable, Mapping
from typing import Final, Literal

from propulse import observability
from propulse.domain.adaptation import Adaptation, GatedAttempt
from propulse.domain.claim_diff import ClaimDiff
from propulse.domain.components import Component
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.offers import Offer
from propulse.observability.envelope import PayloadInput
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt_reasons import (
    MAX_ATTEMPTS,
    flagged_kept_reason,
    rejected_reason,
)
from propulse.ports.errors import (
    AdaptationError,
    CostCapExceeded,
    NoCvImported,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)

ADAPTED_EVENT: Final = "offer.adapted"
FAILED_EVENT: Final = "offer.adapt_failed"
SKIPPED_EVENT: Final = "offer.adapt_skipped"
CHECK_FAILED_EVENT: Final = "offer.claim_check_failed"
TONE_FAILED_EVENT: Final = "offer.tone_check_failed"
KEYWORD_FAILED_EVENT: Final = "offer.keyword_check_failed"
LANGUAGE_FAILED_EVENT: Final = "offer.language_check_failed"
ATTEMPT_FAILED_EVENT: Final = "offer.adapt_attempt_failed"
STATUS_TONE_FLAGGED: Final = "tone_flagged"
STATUS_KEYWORDS_FLAGGED: Final = "keywords_flagged"
STATUS_FLAGGED: Final = "flagged"
REJECTED_EVENT: Final = "offer.adapt_rejected"
STATUS_CACHE_HIT: Final = "cache_hit"
STATUS_REJECTED: Final = "rejected"
SKIP_CODES: Final[dict[type[Exception], str]] = {
    OfferNotHydrated: "offer_not_hydrated",
    OfferNotScored: "offer_not_scored",
    NoCvImported: "no_cv_imported",
}

type Elapsed = Callable[[], int]
"""The milliseconds since the run started, read from the stage's clock at each call."""
type PageUrl = Callable[[int], str]
type Progress = Callable[[str], None]


def no_progress(line: str) -> None:
    """The progress sink of a run nobody follows."""
    return None


def relative_page(display_no: int) -> str:
    """The package page of an Offer number, relative to the app's origin."""
    return f"/offers/{display_no}/package"


def attempt_line(attempt: int) -> str:
    """``Attempt n of 3``: the progress line of an attempt starting."""
    return f"Attempt {attempt} of {MAX_ATTEMPTS}"


def gate_failed_lines(gated: GatedAttempt, attempt: int) -> tuple[str, ...]:
    """One ``Attempt n of 3: <gate> check failed`` line per gate the attempt failed; codes only."""
    failed = (
        ("claim", not gated.verdict.passed),
        ("language", gated.detected is not None),
        ("tone", not gated.tone.passed),
        ("keyword", bool(gated.missing)),
    )
    return tuple(f"{attempt_line(attempt)}: {gate} check failed" for gate, hit in failed if hit)


def cv_hash(document: CvDocument) -> str:
    """The short hash of a CV's canonical JSON: what entries carry instead of the CV."""
    return short_hash(document.model_dump_json())


def verdict_payload(verdict: ClaimDiff) -> dict[str, int | tuple[str, ...]]:
    """Counts, verdict codes and the dropped fingerprints; never a claim's text."""
    return {
        "fabrications": len(verdict.fabrications),
        "drops": len(verdict.drops),
        **verdict.reason_counts(),
        "dropped_fingerprints": tuple(claim.fingerprint for claim in verdict.drops),
    }


def _emit_gate_failed(
    event: str,
    offer: Offer,
    gated: GatedAttempt,
    run_key: str,
    digest: str,
    payload: Mapping[str, PayloadInput],
) -> None:
    observability.emit(
        event,
        component=Component.CV_ADAPTER,
        level="warning",
        offer_id=offer.id,
        run_key=run_key,
        input_hash=digest,
        output_hash=cv_hash(gated.output),
        status="failed",
        payload=payload,
    )


def emit_gate_failures(
    offer: Offer, gated: GatedAttempt, run_key: str, digest: str, attempt: int
) -> None:
    """One entry per gate the attempt failed: claim, language, tone, then keyword.

    Args:
        offer: The Offer.
        gated: The attempt.
        run_key: The run's key.
        digest: The run's input hash.
        attempt: The attempt's number, from 1.
    """
    if not gated.verdict.passed:
        claim = {"attempt": attempt, **verdict_payload(gated.verdict)}
        _emit_gate_failed(CHECK_FAILED_EVENT, offer, gated, run_key, digest, claim)
    if gated.detected is not None:
        language = {"attempt": attempt, "detected_language": gated.detected}
        _emit_gate_failed(LANGUAGE_FAILED_EVENT, offer, gated, run_key, digest, language)
    if not gated.tone.passed:
        tone = {
            "attempt": attempt,
            "violations": len(gated.tone.violations),
            **gated.tone.rule_counts(),
        }
        _emit_gate_failed(TONE_FAILED_EVENT, offer, gated, run_key, digest, tone)
    if gated.missing:
        keywords = {"attempt": attempt, "missing_keywords": len(gated.missing)}
        _emit_gate_failed(KEYWORD_FAILED_EVENT, offer, gated, run_key, digest, keywords)


def emit_attempt_failed(
    offer: Offer, run_key: str, digest: str, attempt: int, error: Exception
) -> None:
    """A call failed on a retry after a usable attempt, which is kept flagged."""
    observability.emit(
        ATTEMPT_FAILED_EVENT,
        component=Component.CV_ADAPTER,
        level="warning",
        offer_id=offer.id,
        run_key=run_key,
        input_hash=digest,
        status="degraded" if isinstance(error, CostCapExceeded) else "failed",
        payload={"attempt": attempt, **observability.describe_error(error)},
    )


def flagged_kept_result(
    offer: Offer,
    gated: GatedAttempt,
    run_key: str,
    digest: str,
    page_url: PageUrl,
    elapsed: Elapsed,
) -> StageResult[Adaptation]:
    """A rerun still flagged (tone or keywords) over a clean adaptation: nothing stored.

    Args:
        offer: The Offer.
        gated: The rerun's kept attempt, flagged.
        run_key: The rerun's key.
        digest: The run's input hash.
        page_url: The package page of an Offer number, named by the reason.
        elapsed: The run's elapsed milliseconds.

    Returns:
        ``failed``, its reason saying the clean adaptation stays current.
    """
    tone_failed = not gated.tone.passed
    keywords_failed = bool(gated.missing)
    status = STATUS_TONE_FLAGGED if tone_failed else STATUS_KEYWORDS_FLAGGED
    observability.emit(
        REJECTED_EVENT,
        component=Component.CV_ADAPTER,
        level="warning",
        offer_id=offer.id,
        run_key=run_key,
        input_hash=digest,
        output_hash=cv_hash(gated.output),
        status=STATUS_FLAGGED if tone_failed and keywords_failed else status,
        duration_ms=elapsed(),
        payload={
            "attempts": MAX_ATTEMPTS,
            "violations": len(gated.tone.violations),
            **gated.tone.rule_counts(),
            "missing_keywords": len(gated.missing),
        },
    )
    page = page_url(offer.display_no)
    return StageResult(
        status="failed",
        reason=flagged_kept_reason(
            offer.display_no, page, tone=tone_failed, keywords=keywords_failed
        ),
        run_key=run_key,
        duration_ms=elapsed(),
        kept_current=True,
    )


def rejected_result(
    offer: Offer,
    gated: GatedAttempt,
    run_key: str,
    digest: str,
    page_url: PageUrl,
    elapsed: Elapsed,
    *,
    earlier_pass: bool,
) -> StageResult[Adaptation]:
    """Every attempt failed a blocking gate; the rejection is already stored.

    Args:
        offer: The Offer.
        gated: The last attempt.
        run_key: The run's key.
        digest: The run's input hash.
        page_url: The package page of an Offer number, named by the reason.
        elapsed: The run's elapsed milliseconds.
        earlier_pass: An adaptation is already stored under the same key.

    Returns:
        ``failed``, its reason naming the gates the last attempt failed and the package page.
    """
    observability.emit(
        REJECTED_EVENT,
        component=Component.CV_ADAPTER,
        level="error",
        offer_id=offer.id,
        run_key=run_key,
        input_hash=digest,
        output_hash=cv_hash(gated.output),
        status=STATUS_REJECTED,
        duration_ms=elapsed(),
        payload={
            "attempts": MAX_ATTEMPTS,
            **verdict_payload(gated.verdict),
            "detected_language": gated.detected,
        },
    )
    return StageResult(
        status="failed",
        reason=rejected_reason(
            offer.display_no,
            page_url(offer.display_no),
            earlier_pass=earlier_pass,
            claims=not gated.verdict.passed,
            detected=gated.detected,
        ),
        run_key=run_key,
        duration_ms=elapsed(),
        rejected=True,
    )


def emit_adapted(
    adaptation: Adaptation, key: str, digest: str, duration_ms: int, *, cache_hit: bool
) -> None:
    """An adaptation stored or returned from the cache; counts and versions only."""
    observability.emit(
        ADAPTED_EVENT,
        component=Component.CV_ADAPTER,
        offer_id=adaptation.offer_id,
        run_key=key,
        input_hash=digest,
        output_hash=cv_hash(adaptation.cv_document),
        status=STATUS_CACHE_HIT if cache_hit else "ok",
        duration_ms=duration_ms,
        payload={
            "target_language": adaptation.target_language,
            "cv_version": adaptation.cv_version,
            "prompt_version": adaptation.prompt_version,
            "stored_run_key": adaptation.run_key,
            "tone_violations": len(adaptation.tone_violations),
            "missing_keywords": len(adaptation.missing_keywords),
        },
    )


def cache_hit_result(
    cached: Adaptation, key: str, digest: str, elapsed: Elapsed
) -> StageResult[Adaptation]:
    """A clean adaptation returned from the cache, after its entry; the hit is already metered.

    Args:
        cached: The clean adaptation stored under ``key``.
        key: The run's cache key.
        digest: The run's input hash.
        elapsed: The run's elapsed milliseconds.

    Returns:
        ``ok`` with ``cached``, marked as a cache hit.
    """
    emit_adapted(cached, key, digest, elapsed(), cache_hit=True)
    return StageResult(
        status="ok", run_key=key, duration_ms=elapsed(), artifact=cached, cache_hit=True
    )


def audited_inputs[T](offer: Offer, read: Callable[[Offer], T]) -> T:
    """``read(offer)``, a failed precondition or read audited before it is raised again.

    :meth:`AdaptStage.run` reads its inputs through it; an Ensemble caller of
    ``AdaptStage.inputs_of`` may too, since ``inputs_of`` emits nothing itself.

    Args:
        offer: The Offer.
        read: Reads the run's inputs, raising on a missing precondition.

    Returns:
        What ``read`` returned.

    Raises:
        OfferNotHydrated: After an ``offer.adapt_skipped`` entry with its code.
        OfferNotScored: After an ``offer.adapt_skipped`` entry with its code.
        NoCvImported: After an ``offer.adapt_skipped`` entry with its code.
        StoreError: After an ``offer.adapt_failed`` entry describing the error.
    """
    try:
        return read(offer)
    except (AdaptationError, NoCvImported) as err:
        observability.emit(
            SKIPPED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            offer_id=offer.id,
            status=SKIP_CODES.get(type(err), type(err).__name__),
        )
        raise
    except StoreError as err:
        observability.emit(
            FAILED_EVENT,
            component=Component.CV_ADAPTER,
            level="error",
            offer_id=offer.id,
            status="failed",
            payload=observability.describe_error(err),
        )
        raise


def failed_result(
    offer: Offer,
    key: str,
    digest: str,
    status: Literal["degraded", "failed"],
    reason: str,
    error: Exception,
    elapsed: Elapsed,
) -> StageResult[Adaptation]:
    """A model, the cost cap or the store failed the run; nothing was stored.

    Args:
        offer: The Offer.
        key: The run's cache key.
        digest: The run's input hash.
        status: ``degraded`` when the cost cap refused a call, else ``failed``.
        reason: The result's reason.
        error: The failure, described in the entry.
        elapsed: The run's elapsed milliseconds.

    Returns:
        ``degraded`` or ``failed`` with ``reason``.
    """
    observability.emit(
        FAILED_EVENT,
        component=Component.CV_ADAPTER,
        level="warning" if status == "degraded" else "error",
        offer_id=offer.id,
        run_key=key,
        input_hash=digest,
        status=status,
        duration_ms=elapsed(),
        payload=observability.describe_error(error),
    )
    return StageResult(
        status=status,
        reason=reason,
        run_key=key,
        duration_ms=elapsed(),
        cost_capped=isinstance(error, CostCapExceeded),
    )
