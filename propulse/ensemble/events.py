"""The Ensemble's audit entries, components ``ensemble`` and ``judge``: never any text.

Counts, codes, scores and hashes only.

- ``ensemble.skipped``: a precondition failed before any call; its status is the code the
  baseline adaptation records (``offer_not_hydrated``, ``offer_not_scored``,
  ``no_cv_imported``). ``ensemble.failed``: the inputs could not be read, or the run broke
  after reading them (its error's type only).
- ``ensemble.started``: the run's input hash, configuration version and adapter count.
- ``ensemble.node_completed``: one per candidate, with its adapter, role, run key, duration
  and output hash.
- ``ensemble.node_dropped``: one per dropped node, with its adapter, role, run key, duration
  and reason (``timeout`` or an error type).
- ``ensemble.candidate_kept``: one per candidate that passed its gate (story 4.2), with its
  adapter, role, gate run key, gate duration, the gated CV's hash and the Offer keywords it
  misses (flagged only).
- ``ensemble.candidate_discarded``: one per candidate a gate discarded (story 4.2), with its
  adapter, role, gate run key, gate duration, the gates that rejected it and their rule codes
  (``<gate>:<code>``, never CV text).

Run keys: an adapter's call is recorded under its stage ``ensemble:<adapter>``, and its gate's
extractor call under its own stage ``ensemble:<adapter>:gate``, so the cost ledger tells a
candidate's generation apart from its gate. The gate entries carry the gate's key.
- ``judge.scored`` (component ``judge``, story 4.3), once the run is stored: the stored run's
  id, the Judge's run key, its winner, the order the survivors were ``shown`` in, the judged
  ``adapters`` and, for each of the four scores (the Judge's keyword recall, narrative
  coherence and tone alignment, and the computed section-header regularity), one value per
  adapter in that order, read from the stored rows; never a verdict or a rationale: those stay
  in the encrypted store. ``judge.unavailable``: the Judge gave no decision, with the reason.
  ``judge.dominated_pick`` (a warning): another survivor beats the winner on all three of the
  Judge's criteria. None of them for a run that was not stored.
- ``ensemble.completed``: the candidate, dropped, survivor and discarded counts, the winner
  (``None`` without one), the stored run's id (``None`` without a repository), and the run's
  status: ``ok`` with two survivors or more,
  ``degraded`` with one, ``no_survivor`` with none, ``judge_unavailable`` when the Judge gave
  no decision, with the reason when it is not ``ok`` (cut to 200 characters; the stored run
  keeps it whole). It comes last, once the run is stored.
"""

from collections.abc import Callable, Mapping
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.ensemble import DiscardedCandidate, EnsembleAdapter, EnsembleRun, RunStatus
from propulse.domain.ensemble_record import EnsembleRecord, dominating, kept_rows
from propulse.domain.hashing import short_hash
from propulse.domain.offers import Offer
from propulse.ports.errors import NoCvImported, OfferNotHydrated, OfferNotScored, StoreError

SKIPPED_EVENT: Final = "ensemble.skipped"
FAILED_EVENT: Final = "ensemble.failed"
STARTED_EVENT: Final = "ensemble.started"
NODE_COMPLETED_EVENT: Final = "ensemble.node_completed"
NODE_DROPPED_EVENT: Final = "ensemble.node_dropped"
CANDIDATE_KEPT_EVENT: Final = "ensemble.candidate_kept"
CANDIDATE_DISCARDED_EVENT: Final = "ensemble.candidate_discarded"
COMPLETED_EVENT: Final = "ensemble.completed"
JUDGE_SCORED_EVENT: Final = "judge.scored"
JUDGE_UNAVAILABLE_EVENT: Final = "judge.unavailable"
JUDGE_DOMINATED_EVENT: Final = "judge.dominated_pick"
SCORE_NAMES: Final = (
    "keyword_recall",
    "narrative_coherence",
    "tone_alignment",
    "section_header_regularity",
)
"""The four scores of ``judge.scored``, each a tuple in the order of its ``adapters``."""
MAX_PAYLOAD_TEXT: Final = 200
"""The longest payload string an entry carries; a longer run reason is cut there, and stays
whole in the stored run."""
SKIP_CODES: Final[dict[type[Exception], str]] = {
    OfferNotHydrated: "offer_not_hydrated",
    OfferNotScored: "offer_not_scored",
    NoCvImported: "no_cv_imported",
}
"""The same codes as the baseline adaptation's ``offer.adapt_skipped`` entries."""
COMPLETED_LEVELS: Final[dict[RunStatus, observability.Level]] = {
    RunStatus.OK: "info",
    RunStatus.DEGRADED: "warning",
    RunStatus.NO_SURVIVOR: "error",
    RunStatus.JUDGE_UNAVAILABLE: "warning",
}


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


def rule_codes(discarded: DiscardedCandidate) -> tuple[str, ...]:
    """Each failure's rule codes as ``<gate>:<code>``; a gate without a code as ``<gate>``."""
    codes: list[str] = []
    for failure in discarded.failures:
        gate = failure.gate.value
        codes.extend((f"{gate}:{code}" for code in failure.codes) if failure.codes else (gate,))
    return tuple(codes)


def emit_nodes(
    offer: Offer,
    run: EnsembleRun,
    run_keys: Mapping[EnsembleAdapter, str],
    gate_run_keys: Mapping[EnsembleAdapter, str],
    input_hash: str,
) -> None:
    """One entry per node, then one per gated candidate."""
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
    _emit_gated(offer, run, gate_run_keys, input_hash)


def emit_judged(offer: Offer, record: EnsembleRecord, judge_run_key: str, input_hash: str) -> None:
    """The Judge's entries for a stored run, every score read from its rows, with its id.

    ``judge.unavailable`` when the Judge gave no decision; otherwise ``judge.scored``, then
    ``judge.dominated_pick`` when another survivor beats the winner on all three criteria.
    Nothing without a survivor, since no Judge ran.
    """
    run_id = str(record.id)
    if record.judge_failure is not None:
        observability.emit(
            JUDGE_UNAVAILABLE_EVENT,
            component=Component.JUDGE,
            level="warning",
            offer_id=offer.id,
            run_key=judge_run_key,
            input_hash=input_hash,
            status="unavailable",
            duration_ms=record.judge_duration_ms,
            payload={
                "run_id": run_id,
                "reason": record.judge_failure,
                "survivors": len(kept_rows(record)),
            },
        )
        return
    winner = record.winner
    if winner is None:
        return
    judged = [row for row in kept_rows(record) if row.judged]
    observability.emit(
        JUDGE_SCORED_EVENT,
        component=Component.JUDGE,
        offer_id=offer.id,
        run_key=judge_run_key,
        input_hash=input_hash,
        status="scored",
        duration_ms=record.judge_duration_ms,
        payload={
            "run_id": run_id,
            "winner": winner.value,
            "shown": tuple(adapter.value for adapter in record.judge_order),
            "adapters": tuple(row.adapter.value for row in judged),
            **{name: tuple(getattr(row, name) for row in judged) for name in SCORE_NAMES},
        },
    )
    better = dominating(record)
    if better:
        observability.emit(
            JUDGE_DOMINATED_EVENT,
            component=Component.JUDGE,
            level="warning",
            offer_id=offer.id,
            run_key=judge_run_key,
            input_hash=input_hash,
            status="dominated",
            payload={
                "run_id": run_id,
                "winner": winner.value,
                "dominated_by": tuple(adapter.value for adapter in better),
            },
        )


def emit_completed(
    offer: Offer, run: EnsembleRun, input_hash: str, duration_ms: int, *, run_id: UUID | None
) -> None:
    """``ensemble.completed``: the counts, the winner, the stored run's id, the status, why."""
    counts: dict[str, int | str | None] = {
        "candidates": len(run.candidates),
        "dropped": len(run.dropped),
        "survivors": len(run.survivors),
        "discarded": len(run.discarded),
        "winner": None if run.winner is None else run.winner.value,
        "run_id": None if run_id is None else str(run_id),
    }
    reason = run.reason
    observability.emit(
        COMPLETED_EVENT,
        component=Component.ENSEMBLE,
        level=COMPLETED_LEVELS[run.status],
        offer_id=offer.id,
        input_hash=input_hash,
        status=run.status.value,
        duration_ms=duration_ms,
        payload=counts if reason is None else {**counts, "reason": reason[:MAX_PAYLOAD_TEXT]},
    )


def _emit_gated(
    offer: Offer,
    run: EnsembleRun,
    gate_run_keys: Mapping[EnsembleAdapter, str],
    input_hash: str,
) -> None:
    """One ``ensemble.candidate_kept`` per survivor, one ``candidate_discarded`` per discard."""
    for survivor in run.survivors:
        observability.emit(
            CANDIDATE_KEPT_EVENT,
            component=Component.ENSEMBLE,
            offer_id=offer.id,
            run_key=gate_run_keys[survivor.adapter],
            input_hash=input_hash,
            output_hash=short_hash(survivor.cv.model_dump_json()),
            status="kept",
            duration_ms=survivor.gate_duration_ms,
            payload={
                "adapter": survivor.adapter.value,
                "role": survivor.role.value,
                "missing_keywords": survivor.missing_keywords,
            },
        )
    for discarded in run.discarded:
        observability.emit(
            CANDIDATE_DISCARDED_EVENT,
            component=Component.ENSEMBLE,
            level="warning",
            offer_id=offer.id,
            run_key=gate_run_keys[discarded.adapter],
            input_hash=input_hash,
            status="discarded",
            duration_ms=discarded.gate_duration_ms,
            payload={
                "adapter": discarded.adapter.value,
                "role": discarded.role.value,
                "gates": discarded.gates,
                "rule_codes": rule_codes(discarded),
            },
        )
