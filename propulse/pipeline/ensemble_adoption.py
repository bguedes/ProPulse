"""The Ensemble joins generation (story 4.3b): the adapt step runs the baseline, then the Ensemble.

With ``PROPULSE_ENSEMBLE`` on, the composition root wraps the generation job's ``adapt`` stage in
:class:`EnsembleAdapt`, so the stage list and its labels stay as they are:

1. ``AdaptStage.run`` produces the gated baseline, as without the Ensemble. A result that is not
   ``ok`` ends the job as before, and so does a cache hit: a later unforced generation returns
   the latest adaptation under the key, which may be an earlier winner, without a model call. A
   forced run re-runs the baseline, then the Ensemble, also when the baseline's flagged rerun
   was left unstored over the current adaptation (``kept_current``). So an Offer adapted before
   the switch was turned on keeps its baseline until a forced run.
2. The input hash is read once, after the baseline; the adaptation current under the baseline's
   cache key for it is the one the Ensemble may replace. When it is not the baseline just
   stored, or the stored run's key is not the one that hash gives, the inputs changed during the
   run and nothing is adopted.
3. The Ensemble runs on the Offer, gated and judged, and its run is stored (story 4.3).
4. With a winner (status ``ok`` or ``degraded``), the winner is stored as a new adaptation under
   the baseline's cache key, so the package, the Brief, the answers and Copy Package, which all
   read the latest adaptation under that key, read it. It carries the winner's CV and missing
   keywords, no tone violation (a tone violation discards a candidate in the Ensemble), its
   adapter's prompt version, a run key derived from the stored run, ``source = "ensemble"``, the
   run's id and the winner. A keyword-flagged winner may replace a clean baseline: the Judge
   scored keyword recall, and picked it anyway. Once it is stored, a zero-cost ledger row under
   its run key points at the winner's own call, so the Brief's marker names the model that
   wrote it; a row that cannot be written only leaves the marker out.
5. Otherwise (``no_survivor``, ``judge_unavailable``, an Ensemble that raised, ``EnsembleBusy``
   and the cost cap included, changed inputs, an unknown prompt version, or a winner that could
   not be stored), the current adaptation stays: a fallback is recorded against its run key,
   with the reason, and the job's result stays the baseline's, its duration the whole step's. A
   transient reason ends with how to try again. The Ensemble never fails the job.

A re-run of the Ensemble alone (story 4.6) hands its stored run to :meth:`EnsembleAdapt.adopt`,
which settles it over the current adaptation exactly as steps 4 and 5 do, the baseline never
recomputed.

Progress lines: ``Ensemble: three adapters writing``, then ``Ensemble: winner recruiter (ok)`` or
``Ensemble: kept the baseline: <reason>``. Entries, component ``ensemble``: ``ensemble.adopted``
(the run's id and the winner), ``ensemble.fallback`` (the reason, cut to 200 characters in its
payload and whole in its detail, and the run's id when one was stored) and
``ensemble.marker_unlinked`` (the ledger row could not be written). No line and no entry
carries a word of a CV.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from propulse import observability
from propulse.domain.adaptation import ENSEMBLE, Adaptation, NewAdaptation, run_key
from propulse.domain.components import Component
from propulse.domain.ensemble import EnsembleAdapter, ensemble_run_key, ensemble_run_key_of
from propulse.domain.ensemble_adoption import (
    NewEnsembleFallback,
    adopted_run_key,
    clip_reason,
    fallback_reason,
)
from propulse.domain.ensemble_record import EnsembleRecord
from propulse.domain.offers import Offer, TargetLanguage
from propulse.pipeline.results import StageResult
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.cost import CostLedger
from propulse.ports.ensemble import EnsembleFallbackRepository
from propulse.ports.errors import CostCapExceeded, EnsembleBusy, LlmUnavailable, StoreError

ADOPTED_EVENT: Final = "ensemble.adopted"
FALLBACK_EVENT: Final = "ensemble.fallback"
UNLINKED_EVENT: Final = "ensemble.marker_unlinked"
WRITING_LINE: Final = "Ensemble: three adapters writing"
RETRY_HINT: Final = "re-run generation with force to try the Ensemble again"
COST_CAP_REASON: Final = f"the cost cap refused a call; {RETRY_HINT}"
BUSY_REASON: Final = f"the Ensemble was already running on this Offer; {RETRY_HINT}"
UNAVAILABLE_REASON: Final = f"a model was unavailable; {RETRY_HINT}"
STORE_REASON: Final = f"the store failed; {RETRY_HINT}"
NOT_STORED_REASON: Final = f"the winner could not be stored; {RETRY_HINT}"
INPUTS_CHANGED_REASON: Final = "the inputs changed during the run"
NO_PROMPT_REASON: Final = "the winner's prompt version is unknown"
_MS_PER_S: Final = 1000
MAX_PAYLOAD_TEXT: Final = 200
"""The longest payload string an entry carries; the whole reason goes to its detail."""

type Progress = Callable[[str], None]
type AdaptRun = Callable[..., StageResult[Adaptation]]
type RunEnsemble = Callable[[Offer], EnsembleRecord]
type InputHash = Callable[[Offer], str]


def winner_line(winner: EnsembleAdapter, status: str) -> str:
    """``Ensemble: winner recruiter (ok)``."""
    return f"Ensemble: winner {winner.value} ({status})"


def fallback_line(reason: str) -> str:
    """``Ensemble: kept the baseline: <reason>``."""
    return f"Ensemble: kept the baseline: {reason}"


def raised_reason(error: Exception) -> str:
    """Why an Ensemble that raised gave no CV, never from its message.

    The cost cap, a run already in progress, a model unavailable or the store, each transient
    and ending with how to try again; or else the error's type.
    """
    if isinstance(error, CostCapExceeded):
        return COST_CAP_REASON
    if isinstance(error, EnsembleBusy):
        return BUSY_REASON
    if isinstance(error, LlmUnavailable):
        return UNAVAILABLE_REASON
    if isinstance(error, StoreError):
        return STORE_REASON
    return f"the Ensemble failed: {type(error).__name__}"


def _no_progress(line: str) -> None:
    return None


def adoption_of(
    record: EnsembleRecord,
    adapter: EnsembleAdapter,
    *,
    run_key: str,
    cache_key: str,
    target_language: TargetLanguage,
    cv_version: int,
    prompt: str | None,
    overridden: bool = False,
    unjudged: bool = False,
) -> NewAdaptation | None:
    """The adaptation adopting ``adapter``'s stored candidate of ``record`` under ``cache_key``.

    Shared by the Judge's winner (story 4.3b) and Bruno's choice (story 4.5): the candidate's CV
    and missing keywords, no tone violation (a tone violation discards a candidate in the
    Ensemble), its adapter's prompt version, ``source = "ensemble"``, the run's id and the
    adapter; ``overridden`` when Bruno chose it over the Judge's winner, ``unjudged`` when he
    chose it on a run without one.

    Returns:
        ``None`` when the prompt version is unknown or the run kept no CV for ``adapter``.
    """
    row = record.candidate(adapter)
    if prompt is None or row is None or row.cv is None:
        return None
    return NewAdaptation(
        run_key=run_key,
        cache_key=cache_key,
        offer_id=record.offer_id,
        cv_document=row.cv,
        target_language=target_language,
        cv_version=cv_version,
        prompt_version=prompt,
        tone_violations=(),
        missing_keywords=row.missing_keywords,
        source=ENSEMBLE,
        ensemble_run_id=record.id,
        ensemble_winner=adapter.value,
        ensemble_overridden=overridden,
        ensemble_unjudged=unjudged,
    )


def link_marker(
    ledger: CostLedger, offer: Offer, adopted: Adaptation, adapter: EnsembleAdapter, own: str
) -> None:
    """The zero-cost ledger row naming the adopted candidate's own call, ``own``.

    A failure only unmarks it: the adaptation stays adopted, the Brief shows no marker, and
    ``ensemble.marker_unlinked`` says so.
    """
    try:
        ledger.record_cache_hit(adapter.role.value, adopted.run_key, own)
    except Exception as err:  # the adaptation stays adopted; the Brief shows no marker
        observability.emit(
            UNLINKED_EVENT,
            component=Component.ENSEMBLE,
            level="warning",
            offer_id=offer.id,
            run_key=adopted.run_key,
            status="unlinked",
            payload=observability.describe_error(err),
        )


class EnsembleAdapt:
    """The ``adapt`` stage with the Ensemble after the baseline; see the module docstring."""

    def __init__(
        self,
        adapt: AdaptRun,
        run_ensemble: RunEnsemble,
        *,
        adaptations: AdaptationRepository,
        fallbacks: EnsembleFallbackRepository,
        ledger: CostLedger,
        input_hash: InputHash,
        adapt_config: str,
        prompt_versions: Callable[[], dict[EnsembleAdapter, str]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Wire the stage.

        Args:
            adapt: ``AdaptStage.run(offer, force=, on_progress=)``: the gated baseline.
            run_ensemble: Runs the Ensemble on an Offer and answers the stored run; one run per
                Offer at a time (``EnsembleService``), raising ``EnsembleBusy`` otherwise.
            adaptations: The append-only adaptations, where a winner is stored.
            fallbacks: Where a kept adaptation's reason is recorded.
            ledger: The cost ledger, for the row linking a winner to its own call.
            input_hash: The Offer's adaptation input hash (``AdaptStage.inputs_of``), which the
                baseline's cache key and the Ensemble's run keys are derived from.
            adapt_config: The adaptation stage's configuration version, for its cache key.
            prompt_versions: Each adapter's prompt hash, the winner's stored as its prompt
                version.
            clock: A monotonic clock in seconds, for the duration.
        """
        self._adapt = adapt
        self._run_ensemble = run_ensemble
        self._adaptations = adaptations
        self._fallbacks = fallbacks
        self._ledger = ledger
        self._input_hash = input_hash
        self._adapt_config = adapt_config
        self._prompt_versions = prompt_versions
        self._clock = clock

    def run(
        self, offer: Offer, *, force: bool = False, on_progress: Progress | None = None
    ) -> StageResult[Adaptation]:
        """The baseline, then the Ensemble; never raises for the Ensemble's sake.

        Args:
            offer: The Offer.
            force: Re-run the baseline even when its inputs were adapted, then the Ensemble.
            on_progress: Receives the baseline's lines, then the Ensemble's.

        Returns:
            The baseline's result when the Ensemble does not run or gives no winner (its
            duration then the whole step's); else ``ok`` with the adopted winner.

        Raises:
            OfferNotHydrated: As ``AdaptStage.run``; nothing was called.
            OfferNotScored: Likewise.
            NoCvImported: Likewise.
            StoreError: The baseline's inputs could not be read.
        """
        progress = _no_progress if on_progress is None else on_progress
        started = self._clock()
        baseline = self._adapt(offer, force=force, on_progress=progress)
        artifact = baseline.artifact
        fresh = baseline.status == "ok" and not baseline.cache_hit and artifact is not None
        if not (fresh or (force and baseline.kept_current)):
            return baseline
        step = _Step(offer, baseline, started, progress)
        try:
            digest = self._input_hash(offer)
            current = self._adaptations.latest_cached(run_key(offer.id, digest, self._adapt_config))
        except Exception as err:  # the inputs or the store: the baseline stays
            return self._fallback(step, artifact, None, raised_reason(err))
        if current is None or (artifact is not None and current.run_key != artifact.run_key):
            return self._fallback(step, current or artifact, None, INPUTS_CHANGED_REASON)
        progress(WRITING_LINE)
        try:
            record = self._run_ensemble(offer)
        except Exception as err:  # the Ensemble never fails the job: the current one stays
            kept = self._fallback(step, current, None, raised_reason(err))
            capped = isinstance(err, CostCapExceeded)  # a structured mark (story 9.4)
            return kept.model_copy(update={"cost_capped": True}) if capped else kept
        return self._settle(step, current, record, digest)

    def adopt(self, offer: Offer, record: EnsembleRecord) -> Adaptation | None:
        """Adopt the winner of a re-run (story 4.6) over the current adaptation; never raises.

        The re-run ran the Ensemble alone, so nothing of the baseline is recomputed: the winner
        is adopted over the adaptation current under the baseline's cache key exactly as after
        a generation (:meth:`_settle`), or that adaptation stays and the fallback is recorded
        against it. Without a current adaptation under the cache key its inputs give now (the
        Offer was never adapted, or its inputs changed since), nothing is adopted or recorded,
        and ``ensemble.fallback`` says so (``no_current_adaptation``).

        Returns:
            The adopted winner, or ``None`` when the current adaptation stays.
        """
        try:
            digest = self._input_hash(offer)
            current = self._adaptations.latest_cached(run_key(offer.id, digest, self._adapt_config))
        except Exception as err:  # the inputs or the store: nothing to adopt over
            observability.emit(
                FALLBACK_EVENT,
                component=Component.ENSEMBLE,
                level="error",
                offer_id=offer.id,
                status="not_recorded",
                payload={"reason": raised_reason(err), "run_id": str(record.id)},
            )
            return None
        if current is None:  # never adapted, or its inputs changed since: nothing to replace
            observability.emit(
                FALLBACK_EVENT,
                component=Component.ENSEMBLE,
                level="warning",
                offer_id=offer.id,
                status="no_current_adaptation",
                payload={"run_id": str(record.id)},
            )
            return None
        baseline: StageResult[Adaptation] = StageResult(
            status="ok", run_key=current.run_key, duration_ms=0, artifact=current
        )
        step = _Step(offer, baseline, self._clock(), _no_progress)
        settled = self._settle(step, current, record, digest)
        adopted = settled.artifact
        return None if adopted is None or adopted.run_key == current.run_key else adopted

    def _settle(
        self, step: "_Step", current: Adaptation, record: EnsembleRecord, digest: str
    ) -> StageResult[Adaptation]:
        """Adopt the run's winner over ``current``, or keep ``current`` and say why."""
        offer = step.offer
        if record.run_key != ensemble_run_key_of(offer.id, digest, record.config_version):
            return self._fallback(step, current, record, INPUTS_CHANGED_REASON)
        reason = fallback_reason(record)
        winner = record.winner
        if reason is not None or winner is None:  # a run without a winner has a reason
            return self._fallback(step, current, record, reason or NO_PROMPT_REASON)
        new = adoption_of(
            record,
            winner,
            run_key=adopted_run_key(record.run_key, record.id),
            cache_key=current.cache_key,
            target_language=current.target_language,
            cv_version=current.cv_version,
            prompt=self._prompt_versions().get(winner),
        )
        if new is None:
            return self._fallback(step, current, record, NO_PROMPT_REASON)
        try:
            adopted = self._adaptations.add(new)
        except Exception:  # the winner could not be stored: the current one stays
            return self._fallback(step, current, record, NOT_STORED_REASON)
        own = ensemble_run_key(winner, offer.id, digest, record.config_version)
        link_marker(self._ledger, offer, adopted, winner, own)
        observability.emit(
            ADOPTED_EVENT,
            component=Component.ENSEMBLE,
            offer_id=offer.id,
            run_key=adopted.run_key,
            status=record.status.value,
            payload={"run_id": str(record.id), "winner": winner.value},
        )
        step.progress(winner_line(winner, record.status.value))
        return StageResult(
            status="ok",
            run_key=adopted.run_key,
            duration_ms=self._elapsed_ms(step.started),
            artifact=adopted,
        )

    def _fallback(
        self,
        step: "_Step",
        target: Adaptation | None,
        record: EnsembleRecord | None,
        reason: str,
    ) -> StageResult[Adaptation]:
        """Keep the current adaptation: record why against it, audit it, say it.

        Returns:
            The baseline's result, its duration the whole step's.
        """
        reason = clip_reason(reason)
        run_id = None if record is None else record.id
        offer = step.offer
        try:
            if target is not None:
                self._fallbacks.add(
                    NewEnsembleFallback(
                        offer_id=offer.id,
                        adaptation_run_key=target.run_key,
                        ensemble_run_id=run_id,
                        reason=reason,
                    )
                )
        except Exception as err:  # the Brief then shows no banner; the job still succeeds
            observability.emit(
                FALLBACK_EVENT,
                component=Component.ENSEMBLE,
                level="error",
                offer_id=offer.id,
                run_key=target.run_key if target is not None else None,
                status="not_recorded",
                payload={"reason": reason[:MAX_PAYLOAD_TEXT]} | observability.describe_error(err),
                detail={"reason": reason},
            )
        else:
            observability.emit(
                FALLBACK_EVENT,
                component=Component.ENSEMBLE,
                level="warning",
                offer_id=offer.id,
                run_key=None if target is None else target.run_key,
                status="baseline_kept",
                payload={
                    "reason": reason[:MAX_PAYLOAD_TEXT],
                    "run_id": None if run_id is None else str(run_id),
                },
                detail={"reason": reason},
            )
        step.progress(fallback_line(reason))
        return step.baseline.model_copy(update={"duration_ms": self._elapsed_ms(step.started)})

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))


@dataclass(frozen=True)
class _Step:
    """One run of the step: its Offer, the baseline's result, when it started, its sink."""

    offer: Offer
    baseline: StageResult[Adaptation]
    started: float
    progress: Progress
