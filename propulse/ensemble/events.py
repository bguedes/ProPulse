"""The Ensemble's audit entries, component ``ensemble``: counts, codes and hashes, never text.

- ``ensemble.skipped``: a precondition failed before any call; its status is the code the
  baseline adaptation records (``offer_not_hydrated``, ``offer_not_scored``,
  ``no_cv_imported``). ``ensemble.failed``: the inputs could not be read, or the run broke
  after reading them (its error's type only).
- ``ensemble.started``: the run's input hash, configuration version and adapter count.
- ``ensemble.node_completed``: one per candidate, with its adapter, role, run key, duration
  and output hash.
- ``ensemble.node_dropped``: one per dropped node, with its adapter, role, run key, duration
  and reason (``timeout`` or an error type).
- ``ensemble.completed``: the candidate and dropped counts; ``ok`` with two candidates or
  more, ``degraded`` with one, ``failed`` with none.
"""

from collections.abc import Callable, Mapping
from typing import Final

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.ensemble import EnsembleAdapter, EnsembleRun
from propulse.domain.hashing import short_hash
from propulse.domain.offers import Offer
from propulse.ports.errors import NoCvImported, OfferNotHydrated, OfferNotScored, StoreError

SKIPPED_EVENT: Final = "ensemble.skipped"
FAILED_EVENT: Final = "ensemble.failed"
STARTED_EVENT: Final = "ensemble.started"
NODE_COMPLETED_EVENT: Final = "ensemble.node_completed"
NODE_DROPPED_EVENT: Final = "ensemble.node_dropped"
COMPLETED_EVENT: Final = "ensemble.completed"
SKIP_CODES: Final[dict[type[Exception], str]] = {
    OfferNotHydrated: "offer_not_hydrated",
    OfferNotScored: "offer_not_scored",
    NoCvImported: "no_cv_imported",
}
"""The same codes as the baseline adaptation's ``offer.adapt_skipped`` entries."""
_NORMAL_SURVIVORS: Final = 2


def audited_inputs[T](offer: Offer, read: Callable[[Offer], T]) -> T:
    """``read(offer)``, a failed precondition or read audited before it is raised again.

    Raises:
        OfferNotHydrated: After an ``ensemble.skipped`` entry with its code.
        OfferNotScored: After an ``ensemble.skipped`` entry with its code.
        NoCvImported: After an ``ensemble.skipped`` entry with its code.
        StoreError: After an ``ensemble.failed`` entry naming the error's type.
    """
    try:
        return read(offer)
    except (OfferNotHydrated, OfferNotScored, NoCvImported) as err:
        observability.emit(
            SKIPPED_EVENT,
            component=Component.ENSEMBLE,
            level="warning",
            offer_id=offer.id,
            status=SKIP_CODES[type(err)],
        )
        raise
    except StoreError as err:
        emit_failed(offer, err)
        raise


def emit_failed(offer: Offer, err: Exception) -> None:
    """``ensemble.failed``: the run broke after its inputs were read; the error's type only."""
    observability.emit(
        FAILED_EVENT,
        component=Component.ENSEMBLE,
        level="error",
        offer_id=offer.id,
        status="failed",
        payload=observability.describe_error(err),
    )


def emit_started(offer: Offer, input_hash: str, config_version: str, adapters: int) -> None:
    """``ensemble.started``: the run's hashes and how many adapters run."""
    observability.emit(
        STARTED_EVENT,
        component=Component.ENSEMBLE,
        offer_id=offer.id,
        input_hash=input_hash,
        status="started",
        payload={"config_version": config_version, "adapters": adapters},
    )


def run_status(run: EnsembleRun) -> str:
    """``ok`` with two candidates or more, ``degraded`` with one, ``failed`` with none."""
    survivors = len(run.candidates)
    if survivors >= _NORMAL_SURVIVORS:
        return "ok"
    return "degraded" if survivors else "failed"


def emit_outcome(
    offer: Offer,
    run: EnsembleRun,
    run_keys: Mapping[EnsembleAdapter, str],
    input_hash: str,
    duration_ms: int,
) -> None:
    """One entry per node, then ``ensemble.completed`` with the counts."""
    for candidate in run.candidates:
        observability.emit(
            NODE_COMPLETED_EVENT,
            component=Component.ENSEMBLE,
            offer_id=offer.id,
            run_key=run_keys[candidate.adapter],
            input_hash=input_hash,
            output_hash=short_hash(candidate.cv.model_dump_json()),
            status="ok",
            duration_ms=candidate.duration_ms,
            payload={"adapter": candidate.adapter.value, "role": candidate.role.value},
        )
    for dropped in run.dropped:
        observability.emit(
            NODE_DROPPED_EVENT,
            component=Component.ENSEMBLE,
            level="warning",
            offer_id=offer.id,
            run_key=run_keys[dropped.adapter],
            input_hash=input_hash,
            status="dropped",
            duration_ms=dropped.duration_ms,
            payload={
                "adapter": dropped.adapter.value,
                "role": dropped.role.value,
                "reason": dropped.reason,
            },
        )
    observability.emit(
        COMPLETED_EVENT,
        component=Component.ENSEMBLE,
        level="info" if run.candidates else "error",
        offer_id=offer.id,
        input_hash=input_hash,
        status=run_status(run),
        duration_ms=duration_ms,
        payload={"candidates": len(run.candidates), "dropped": len(run.dropped)},
    )
