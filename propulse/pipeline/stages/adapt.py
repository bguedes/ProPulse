"""The CV adaptation stage: one Offer, one CV, gated four ways (stories 3.1, 3.4, 3.5, 3.6).

The ``CV_ADAPTER`` model rewrites the CV toward the Offer in its ``target_language``, inventing
nothing; each candidate passes the AD-11 gate of :mod:`~propulse.pipeline.stages.adapt_gate`
(claim and language gates block, tone and keyword gates flag). A failure is retried with what
each gate rejected, up to :data:`MAX_ATTEMPTS` attempts. Then the usable attempt with the fewest
flags (the earliest on a tie) is stored as the adaptation, flagged; else the last attempt is
stored as a rejection, never exported, and the result is ``failed``. A flagged result is never
stored over a clean adaptation under the same key. A clean ``ok`` result under the same run key
(AD-8), or, while the Ensemble is on, an Ensemble winner adopted under it (story 4.3b), or,
always, a candidate Bruno chose (story 4.5, AD-23), is returned without a call, as a zero-cost
cache hit, unless the run is forced; the configuration version folds in both prompts, both
chains, the comparator and the three gates.

Preconditions raise before any call, each after an ``offer.adapt_skipped`` entry:
:class:`OfferNotHydrated` without the Offer's full text, :class:`OfferNotScored` without a Score
(so without ``target_language``), :class:`NoCvImported` without a CV. Everything after them
returns a :class:`StageResult`. A caller may follow a run (story 3.7): ``on_progress`` receives
one line per attempt started and one per gate it failed, naming attempt numbers and gate codes
only, never a text. Entries carry run keys, hashes, counts and codes only (AD-18).

Prompts live in :mod:`~propulse.pipeline.stages.adapt_prompts`, entries, progress lines and
unsuccessful results in :mod:`~propulse.pipeline.stages.adapt_events`, stored rows in
:mod:`~propulse.pipeline.stages.adapt_records` (retro item 15). :class:`AdaptStage` keeps the
orchestration and four seams the Ensemble (story 4.1) plugs into: :meth:`~AdaptStage.inputs_of`,
:meth:`~AdaptStage.generate_candidate`, :meth:`~AdaptStage.gate` and :meth:`~AdaptStage.persist`.
"""

import threading
import time
from collections.abc import Callable
from functools import partial
from typing import Final

from propulse.domain.adaptation import Adaptation, AdaptInputs, GatedAttempt, Rejection, run_key
from propulse.domain.claim_diff import COMPARATOR_VERSION
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.keywords import KEYWORDS_VERSION
from propulse.domain.language import LANGUAGE_VERSION
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.run_keys import KEY_SEPARATOR, forced_run_key
from propulse.domain.tone import TONE_VERSION
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages import adapt_events as events
from propulse.pipeline.stages.adapt_events import (
    PageUrl,
    Progress,
    attempt_line,
    cv_hash,
    gate_failed_lines,
)
from propulse.pipeline.stages.adapt_gate import (
    ROLE,
    gate_candidate,
    gate_messages,
    generate_candidate,
)
from propulse.pipeline.stages.adapt_prompts import (
    EXTRACT_PROMPT_PATH,
    adapt_messages,
    feedback_messages,
    load_prompt,
)
from propulse.pipeline.stages.adapt_reasons import MAX_ATTEMPTS
from propulse.pipeline.stages.adapt_records import KeptClean, read_inputs, reusable, store_gated
from propulse.ports.adaptation import AdaptationRepository, RejectionRepository
from propulse.ports.cost import CostLedger
from propulse.ports.errors import CostCapExceeded, LlmError, StoreError
from propulse.ports.inputs import InputsRepository
from propulse.ports.llm import LLMGateway
from propulse.ports.scoring import ScoreRepository

__all__ = [
    "EXTRACT_PROMPT_PATH",
    "MAX_ATTEMPTS",
    "AdaptStage",
    "attempt_line",
    "cv_hash",
    "gate_failed_lines",
    "load_prompt",
]

# The entries' events and statuses, importable from here as before the split (retro item 15).
ADAPTED_EVENT: Final = events.ADAPTED_EVENT
ATTEMPT_FAILED_EVENT: Final = events.ATTEMPT_FAILED_EVENT
CHECK_FAILED_EVENT: Final = events.CHECK_FAILED_EVENT
FAILED_EVENT: Final = events.FAILED_EVENT
KEYWORD_FAILED_EVENT: Final = events.KEYWORD_FAILED_EVENT
LANGUAGE_FAILED_EVENT: Final = events.LANGUAGE_FAILED_EVENT
REJECTED_EVENT: Final = events.REJECTED_EVENT
SKIPPED_EVENT: Final = events.SKIPPED_EVENT
TONE_FAILED_EVENT: Final = events.TONE_FAILED_EVENT
STATUS_CACHE_HIT: Final = events.STATUS_CACHE_HIT
STATUS_FLAGGED: Final = events.STATUS_FLAGGED
STATUS_KEYWORDS_FLAGGED: Final = events.STATUS_KEYWORDS_FLAGGED
STATUS_REJECTED: Final = events.STATUS_REJECTED
STATUS_TONE_FLAGGED: Final = events.STATUS_TONE_FLAGGED

STORE_FAILED: Final = "the adaptation could not be read or written: check the app's output"
_MS_PER_S: Final = 1000

type Adapted = StageResult[Adaptation]


def _new_nonce() -> str:
    return str(uuid7())


class AdaptStage:
    """Adapts the current CV to one Offer at a time; see the module docstring."""

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        inputs: InputsRepository,
        scores: ScoreRepository,
        adaptations: AdaptationRepository,
        rejections: RejectionRepository,
        ledger: CostLedger,
        call_budget_s: float,
        chain_version: str,
        extractor_budget_s: float,
        extractor_chain_version: str,
        prompt: str | None = None,
        extract_prompt: str | None = None,
        page_url: PageUrl = events.relative_page,
        clock: Callable[[], float] = time.monotonic,
        nonce: Callable[[], str] = _new_nonce,
        reuse_adopted: bool = False,
    ) -> None:
        """Wire the stage.

        Args:
            gateway: The one door to the models.
            inputs: The versioned CV inputs and the claims' ``required`` flags.
            scores: The Scores, for each Offer's ``target_language``.
            adaptations: The append-only adaptations, gated.
            rejections: The append-only rejections, never exported.
            ledger: The cost ledger, for cache hits.
            call_budget_s: The budget of one CV_ADAPTER call, in seconds.
            chain_version: The short hash of the CV_ADAPTER chain's rows.
            extractor_budget_s: The budget of one CLAIM_EXTRACTOR call, in seconds.
            extractor_chain_version: The short hash of the CLAIM_EXTRACTOR chain's rows.
            prompt: The adapter's system prompt; ``pipeline/prompts/adapt.md`` by default.
            extract_prompt: The extractor's system prompt;
                ``pipeline/prompts/extract_claims.md`` by default.
            page_url: The package page of an Offer number, named by a rejection's reason.
            clock: A monotonic clock in seconds, for the duration.
            nonce: A fresh string per forced run, so a forced run key is new.
            reuse_adopted: Whether the Ensemble is on (``PROPULSE_ENSEMBLE``, story 4.3b): an
                adopted winner is then a cache hit even when keyword-flagged, and a flagged
                rerun is never stored over it. Off, a winner is treated as any flagged row.
        """
        self._gateway = gateway
        self._inputs = inputs
        self._scores = scores
        self._adaptations = adaptations
        self._rejections = rejections
        self._ledger = ledger
        self._budget = call_budget_s
        self._extractor_budget = extractor_budget_s
        self._prompt = load_prompt() if prompt is None else prompt
        self._extract_prompt = (
            load_prompt(EXTRACT_PROMPT_PATH) if extract_prompt is None else extract_prompt
        )
        prompts = (short_hash(self._prompt), chain_version, short_hash(self._extract_prompt))
        gates = (COMPARATOR_VERSION, TONE_VERSION, LANGUAGE_VERSION, KEYWORDS_VERSION)
        self._config = short_hash(KEY_SEPARATOR.join((*prompts, extractor_chain_version, *gates)))
        self._page_url = page_url
        self._clock = clock
        self._nonce = nonce
        self._lock = threading.Lock()
        self._reuse_adopted = reuse_adopted

    def _reusable(self, cached: Adaptation) -> bool:
        return reusable(cached, reuse_adopted=self._reuse_adopted)

    @property
    def prompt_version(self) -> str:
        """The short hash of the adapter's prompt text."""
        return short_hash(self._prompt)

    @property
    def config_version(self) -> str:
        """The short hash of both prompts, both chains, the comparator and the three gates."""
        return self._config

    def run(
        self, offer: Offer, *, force: bool = False, on_progress: Progress | None = None
    ) -> Adapted:
        """Adapt the current CV to ``offer``; one run at a time in this process.

        Args:
            offer: The Offer.
            force: Call the model even when these inputs were already adapted.
            on_progress: Receives one short English line when each attempt starts
                (``Attempt 2 of 3``) and one per gate an attempt failed (``Attempt 2 of 3: tone
                check failed``); attempt numbers and gate codes only, never a text (story 3.7).

        Returns:
            ``ok`` with the gated adaptation, carrying its flags when no attempt passed the tone
            or keyword gate; ``degraded`` when the cost cap refused a call; ``failed`` when a
            model or the store failed, nothing being stored, or when every attempt failed a
            blocking gate, a rejection being stored.

        Raises:
            OfferNotHydrated: The Offer's full text is missing; nothing was called.
            OfferNotScored: The Offer has no Score; nothing was called.
            NoCvImported: No CV is imported; nothing was called.
            StoreError: The Score, the CV or the claims' flags could not be read.
        """
        with self._lock:
            inputs = events.audited_inputs(offer, self.inputs_of)
            progress = events.no_progress if on_progress is None else on_progress
            return self._run(offer, inputs, force=force, progress=progress)

    def cache_key(self, offer: Offer) -> str:
        """The run key a run on ``offer`` would use now, before any force; nothing is called.

        It follows :meth:`inputs_of` and :attr:`config_version`, and raises as the former does.
        """
        return run_key(offer.id, self.inputs_of(offer).input_hash(), self._config)

    def inputs_of(self, offer: Offer) -> AdaptInputs:
        """The run's inputs, once every precondition holds. An Ensemble entry point (story 4.1).

        Unlike :meth:`run`, it emits no ``offer.adapt_skipped`` entry: the caller audits, for
        instance through :func:`~propulse.pipeline.stages.adapt_events.audited_inputs`.

        Args:
            offer: The Offer.

        Returns:
            The Offer's text and ``target_language``, the current CV, its required claims and
            the Offer's required keywords.

        Raises:
            OfferNotHydrated: The Offer's full text is missing.
            OfferNotScored: The Offer has no Score.
            NoCvImported: No CV is imported.
            StoreError: The Score, the CV or the claims' flags could not be read.
        """
        return read_inputs(offer, self._scores, self._inputs)

    def generate_candidate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        this_run: str,
        *,
        role: LlmRole = ROLE,
        budget_s: float | None = None,
    ) -> CvDocument:
        """One adapter call, the source header put back. An Ensemble entry point (story 4.1).

        Args:
            inputs: The run's inputs, from :meth:`inputs_of`.
            messages: The adapter's conversation so far.
            this_run: The run key the call is recorded under.
            role: The adapter role whose chain answers; ``CV_ADAPTER`` by default.
            budget_s: The call's budget in seconds; the stage's ``call_budget_s`` by default.

        Returns:
            The candidate CV, not yet gated.

        Raises:
            CostCapExceeded: The cost cap refused the call.
            LlmError: The call failed.
        """
        budget = self._budget if budget_s is None else budget_s
        return generate_candidate(self._gateway, inputs, messages, this_run, budget, role=role)

    def gate(
        self,
        inputs: AdaptInputs,
        candidate: CvDocument,
        this_run: str,
        *,
        budget_s: float | None = None,
    ) -> GatedAttempt:
        """The AD-11 gate on ``candidate``. An Ensemble entry point (story 4.1).

        Pure apart from its one ``CLAIM_EXTRACTOR`` call through the gateway. The source header
        is put back first, so a candidate from any generator is gated as it would be exported.

        Args:
            inputs: The run's inputs, from :meth:`inputs_of`.
            candidate: The candidate CV.
            this_run: The run key the extractor call is recorded under.
            budget_s: The extractor call's budget in seconds; the stage's
                ``extractor_budget_s`` by default. An Ensemble gate node passes its own.

        Returns:
            The restored candidate with its claim, tone, keyword and language verdicts.

        Raises:
            CostCapExceeded: The cost cap refused the call.
            LlmError: The call failed.
        """
        budget = self._extractor_budget if budget_s is None else budget_s
        return gate_candidate(
            self._gateway, self._extract_prompt, inputs, candidate, this_run, budget
        )

    def extractor_messages(self, inputs: AdaptInputs, candidate: CvDocument) -> list[ChatMessage]:
        """The messages :meth:`gate` would send for ``candidate``; nothing is called (story 4.6).

        Args:
            inputs: The run's inputs, from :meth:`inputs_of`.
            candidate: The candidate CV.

        Returns:
            The extractor's two messages.
        """
        return gate_messages(self._extract_prompt, inputs, candidate)

    def persist(
        self, offer: Offer, inputs: AdaptInputs, gated: GatedAttempt, this_run: str, cache_key: str
    ) -> Adaptation | Rejection | KeptClean:
        """Store ``gated``. An Ensemble entry point (story 4.1).

        A flagged attempt is never stored over a clean adaptation under ``cache_key``. The caller
        owns two things :meth:`run` does for itself: ``this_run`` must be fresh (never the cache
        key once a row exists under it; see :func:`~propulse.domain.run_keys.forced_run_key`),
        and a call is not serialised with :meth:`run` on the same Offer.

        Args:
            offer: The Offer.
            inputs: The run's inputs, from :meth:`inputs_of`.
            gated: The attempt, from :meth:`gate`.
            this_run: The run's fresh key.
            cache_key: The key a run on these inputs uses before any force.

        Returns:
            The stored rejection when ``gated`` failed a blocking gate; :class:`KeptClean`,
            nothing stored, when it is flagged over a clean adaptation; else the stored
            adaptation, its flags kept.

        Raises:
            StoreError: A row could not be read or written.
        """
        rows = (self._adaptations, self._rejections)
        return store_gated(
            *rows,
            offer,
            inputs,
            gated,
            this_run,
            cache_key,
            self.prompt_version,
            reuse_adopted=self._reuse_adopted,
        )

    def gated_attempt(self, offer: Offer, inputs: AdaptInputs, this_run: str) -> GatedAttempt:
        """The attempts loop of :meth:`run` alone: nothing is read from or stored in the store.

        The single-prompt baseline of the Ensemble's evaluation (story 4.7): up to
        :data:`MAX_ATTEMPTS` attempts, gated and retried with feedback exactly as :meth:`run`
        does; the gate entries are audited as there. The caller decides what to do with an
        attempt that failed a blocking gate.

        Args:
            offer: The Offer, for the audit entries.
            inputs: The run's inputs, built by the caller.
            this_run: The run key the calls are recorded under.

        Returns:
            The first clean attempt, else the usable one with the fewest flags, else the last.

        Raises:
            CostCapExceeded: The cost cap refused a call before any usable attempt.
            LlmError: A call failed before any usable attempt.
        """
        return self._attempts(offer, inputs, this_run, inputs.input_hash(), events.no_progress)

    def _run(
        self, offer: Offer, inputs: AdaptInputs, *, force: bool, progress: Progress
    ) -> Adapted:
        started = self._clock()
        elapsed = partial(self._elapsed_ms, started)
        digest = inputs.input_hash()
        key = run_key(offer.id, digest, self._config)
        capped: list[CostCapExceeded] = []  # a retry the cap refused (story 9.4)
        try:
            cached = self._adaptations.latest_cached(key)
            if cached is not None and self._reusable(cached) and not force:
                self._ledger.record_cache_hit(ROLE.value, key, cached.run_key)
                return events.cache_hit_result(cached, key, digest, elapsed)
            ran_before = cached is not None or self._rejections.latest_cached(key) is not None
            this_run = forced_run_key(key, self._nonce()) if ran_before else key
            gated = self._attempts(offer, inputs, this_run, digest, progress, capped)
            stored = self.persist(offer, inputs, gated, this_run, key)
            if isinstance(stored, KeptClean):
                return _capped(
                    events.flagged_kept_result(
                        offer, gated, this_run, digest, self._page_url, elapsed
                    ),
                    capped,
                )
            if isinstance(stored, Rejection):
                earlier = cached is not None
                result = events.rejected_result(
                    offer, gated, this_run, digest, self._page_url, elapsed, earlier_pass=earlier
                )
                return _capped(result, capped)
        except CostCapExceeded as err:
            return events.failed_result(offer, key, digest, "degraded", str(err), err, elapsed)
        except LlmError as err:
            return events.failed_result(offer, key, digest, "failed", str(err), err, elapsed)
        except StoreError as err:
            return events.failed_result(offer, key, digest, "failed", STORE_FAILED, err, elapsed)
        events.emit_adapted(stored, stored.run_key, digest, elapsed(), cache_hit=False)
        return StageResult(
            status="ok",
            run_key=stored.run_key,
            duration_ms=elapsed(),
            artifact=stored,
            cost_capped=bool(capped),
        )

    def _attempts(  # noqa: PLR0913 - the run's whole context
        self,
        offer: Offer,
        inputs: AdaptInputs,
        this_run: str,
        digest: str,
        progress: Progress,
        capped: list[CostCapExceeded] | None = None,
    ) -> GatedAttempt:
        """Generate and gate up to :data:`MAX_ATTEMPTS` times, through the seams.

        Returns the first clean attempt, else the usable one with the fewest flags (the earliest
        on a tie), else the last one. A call failure is raised only before any usable attempt.
        """
        messages = adapt_messages(self._prompt, inputs)
        usable: GatedAttempt | None = None
        attempt = 1
        while True:
            progress(attempt_line(attempt))
            try:
                candidate = self.generate_candidate(inputs, messages, this_run)
                gated = self.gate(inputs, candidate, this_run)
            except (CostCapExceeded, LlmError) as err:
                if usable is None:
                    raise
                if capped is not None and isinstance(err, CostCapExceeded):
                    capped.append(err)
                events.emit_attempt_failed(offer, this_run, digest, attempt, err)
                return usable
            if gated.passed:
                return gated
            if gated.usable and (usable is None or gated.flag_count < usable.flag_count):
                usable = gated
            events.emit_gate_failures(offer, gated, this_run, digest, attempt)
            for line in gate_failed_lines(gated, attempt):
                progress(line)
            if attempt >= MAX_ATTEMPTS:
                return gated if usable is None else usable
            messages = [*messages, *feedback_messages(gated, inputs.target_language)]
            attempt += 1

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))


def _capped(
    result: StageResult[Adaptation], capped: list[CostCapExceeded]
) -> StageResult[Adaptation]:
    """``result``, marked ``cost_capped`` when the cap refused one of its retries (story 9.4)."""
    return result.model_copy(update={"cost_capped": True}) if capped else result
