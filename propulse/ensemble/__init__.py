"""Ensemble ring: the single agentic stage and the only home of LangGraph (AD-12, ADR-0001).

It may import only ``propulse.domain``, ``propulse.ports`` and ``propulse.observability``,
plus ``langgraph`` and ``langchain_core`` (its prompts and runnables, never a chat model), and
never an I/O library, ``propulse.pipeline`` or a LangChain model client. Only the composition
root reaches this package; the API sees it through a service protocol.

:class:`Ensemble` runs three adapters at once on one Offer (story 4.1): ATS-optimised,
recruiter-optimised and pre-balanced. Each composes its messages from its versioned prompt
(:mod:`propulse.ensemble.prompting`) and makes one call through the adaptation stage's seams,
reached through the :class:`~propulse.ports.adaptation.CandidateSource` port, so through the
injected gateway: every token is metered, capped and audited like any other. Each candidate is
then gated through the same port (story 4.2): a candidate failing the claim, language or tone
gate is discarded and audited, and the run is ``ok``, ``degraded`` or ``no_survivor``. A gate
node's timeout is the ``CLAIM_EXTRACTOR`` call budget plus the same margin. Each call's budget
is its role's call budget from ``config/models.toml``, and its node's timeout that budget plus
:data:`~propulse.domain.ensemble.NODE_TIMEOUT_MARGIN_S`, a safety net behind the gateway's own
deadline. A node that times out or raises is dropped and never run again; its gateway call
retries as its row allows (:mod:`propulse.ensemble.graph`). A run returns only once every call
it started has ended, so nothing it started audits after ``ensemble.completed``.

Once every chain has ended, the Judge (story 4.3) scores the survivors and picks the winner: one
``JUDGE`` call through the injected gateway, its messages composed from ``prompts/judge.md``,
within the ``JUDGE`` call budget, its node's timeout that budget plus the same margin, recorded
under the run key of stage ``ensemble:judge``. The survivors are shown to it in a rotation
derived from that key, recorded with the run, so no adapter always comes first. With a
repository, the whole run is then stored in one unit of work (:meth:`Ensemble.record`); only
then are the Judge's entries (``judge.scored``, ``judge.unavailable``,
``judge.dominated_pick``) and ``ensemble.completed`` audited, with the stored run's id, and a
run that could not be stored is audited ``ensemble.failed`` only. Without a repository nothing
of the Judge is audited. A stored run is read back for display, never recomputed. ``langgraph`` and
``langchain_core`` are imported on the first run, not at import, so booting the app imports
neither, nor the tracing SDK they bring with them. With tracing on (story 4.8), the graph run
is traced through ``langchain-core``'s run tree, which the tracing adapter points at the user's
collector, with no import of ``langsmith`` here.

:meth:`Ensemble.planned_calls` (story 4.6) lists the seven calls a run would make, each with the
messages and schema it would send, so the run's cost can be projected before it runs: the adapters'
messages and the Judge's are composed exactly as a run composes them, and the baseline CV
stands in for each candidate the extractors and the Judge would read. Nothing is called and
nothing is audited.
"""

import math
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from propulse.domain.adaptation import AdaptInputs, GatedAttempt
from propulse.domain.claim_diff import ClaimExtraction
from propulse.domain.cv import CvDocument
from propulse.domain.ensemble import (
    NODE_TIMEOUT_MARGIN_S,
    EnsembleAdapter,
    EnsembleRun,
    JudgeDecision,
    ensemble_gate_run_key,
    ensemble_run_key,
    ensemble_run_key_of,
    judge_order,
    judge_run_key,
)
from propulse.domain.ensemble_estimate import PlannedCall
from propulse.domain.ensemble_record import EnsembleRecord, record_of
from propulse.domain.hashing import short_hash
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.ensemble import events
from propulse.ensemble.prompt_files import config_version, load_judge_prompt, load_prompts
from propulse.ports.adaptation import CandidateSource
from propulse.ports.ensemble import EnsembleRunRepository
from propulse.ports.llm import LLMGateway

if TYPE_CHECKING:
    from langchain_core.prompts import ChatPromptTemplate

    from propulse.ensemble.graph import EnsembleGraph


@dataclass(frozen=True, slots=True)
class _Compiled:
    """The compiled graph, each adapter's template and the Judge's, built once."""

    graph: "EnsembleGraph"
    templates: "dict[EnsembleAdapter, ChatPromptTemplate]"
    judge: "ChatPromptTemplate"


@dataclass(frozen=True, slots=True)
class _Outcome:
    """A finished run, and its stored record when a repository is wired."""

    run: EnsembleRun
    record: EnsembleRecord | None


WORKER_PREFIX: Final = "ensemble"
_MS_PER_S: Final = 1000

__all__ = ["Ensemble"]


def _budget(budgets: Mapping[LlmRole, float], role: LlmRole) -> float:
    """The role's budget, in seconds.

    Raises:
        ValueError: It is missing, or not a positive finite number.
    """
    budget = budgets.get(role)
    if budget is None or not (math.isfinite(budget) and budget > 0):
        raise ValueError(f"{role.value} needs a positive finite call budget, in seconds")
    return budget


class Ensemble:
    """Runs the three adapters concurrently on one Offer, then the Judge; see the module."""

    def __init__(
        self,
        source: CandidateSource,
        *,
        gateway: LLMGateway,
        budgets: Mapping[LlmRole, float],
        chain_versions: Mapping[LlmRole, str],
        prompts: Mapping[EnsembleAdapter, str] | None = None,
        judge_prompt: str | None = None,
        runs: EnsembleRunRepository | None = None,
        clock: Callable[[], float] = time.monotonic,
        node_margin_s: float = NODE_TIMEOUT_MARGIN_S,
    ) -> None:
        """Wire the Ensemble; nothing from LangGraph or LangChain is imported yet.

        Args:
            source: The adaptation stage's seams: the inputs, one adapter call, one gate.
            gateway: The LLM gateway the Judge's call goes through.
            budgets: Each adapter role's call budget, in seconds (``call_budget`` of
                ``config/models.toml``): its gateway call's budget; the ``CLAIM_EXTRACTOR``
                call budget, which sets each gate node's timeout; and the ``JUDGE`` call
                budget, which sets the Judge node's.
            chain_versions: The short hash of each adapter role's chain rows, and of
                ``JUDGE``'s.
            prompts: Each adapter's system prompt; ``ensemble/prompts/<adapter>.md`` with the
                shared fidelity rules, by default.
            judge_prompt: The Judge's system prompt; ``ensemble/prompts/judge.md`` by default.
            runs: Where each run is stored; without it nothing is, and :meth:`record` refuses.
            clock: A monotonic clock, in seconds, for the durations.
            node_margin_s: What each node's timeout adds to its call budget, in seconds.

        Raises:
            ValueError: An adapter role, ``CLAIM_EXTRACTOR`` or ``JUDGE`` has no positive
                finite budget.
            KeyError: An adapter role or ``JUDGE`` has no chain version.
        """
        self._source = source
        self._gateway = gateway
        self._prompts = dict(load_prompts() if prompts is None else prompts)
        self._judge_prompt = load_judge_prompt() if judge_prompt is None else judge_prompt
        self._budgets = {adapter: _budget(budgets, adapter.role) for adapter in EnsembleAdapter}
        self._gate_budget = _budget(budgets, LlmRole.CLAIM_EXTRACTOR)
        self._judge_budget = _budget(budgets, LlmRole.JUDGE)
        self._config = config_version(self._prompts, chain_versions, self._judge_prompt)
        self._runs = runs
        self._clock = clock
        self._margin = node_margin_s
        self._lock = threading.Lock()
        self._compiled: _Compiled | None = None

    @property
    def config_version(self) -> str:
        """The short hash of every prompt, both templates and every chain."""
        return self._config

    @property
    def prompt_versions(self) -> dict[EnsembleAdapter, str]:
        """Each adapter's prompt hash."""
        return {adapter: short_hash(text) for adapter, text in self._prompts.items()}

    def budget_s(self, adapter: EnsembleAdapter) -> float:
        """The adapter's call budget, in seconds."""
        return self._budgets[adapter]

    def node_timeout_s(self, adapter: EnsembleAdapter) -> float:
        """The adapter's node timeout: its call budget plus the margin, in seconds."""
        return self._budgets[adapter] + self._margin

    def gate_timeout_s(self) -> float:
        """A gate node's timeout: the ``CLAIM_EXTRACTOR`` call budget plus the margin, in s."""
        return self._gate_budget + self._margin

    def judge_timeout_s(self) -> float:
        """The Judge node's timeout: the ``JUDGE`` call budget plus the margin, in seconds."""
        return self._judge_budget + self._margin

    def run(self, offer: Offer) -> EnsembleRun:
        """Run the three adapters at once on ``offer``, then the Judge; outside an event loop.

        With a repository, the run is stored before ``ensemble.completed`` is audited.

        Args:
            offer: The Offer, hydrated and scored.

        Returns:
            Every candidate written and every node dropped with its reason, each adapter in
            exactly one of the two; every candidate a survivor or discarded with its gates; the
            Judge's decision, or why it gave none.

        Raises:
            OfferNotHydrated: The Offer's full text is missing; nothing was called.
            OfferNotScored: The Offer has no Score; nothing was called.
            NoCvImported: No CV is imported; nothing was called.
            StoreError: The Score, the CV or the claims' flags could not be read, or the run
                could not be stored.
            Exception: Anything failing after the inputs were read (building the graph or the
                messages, or storing the run, say), after an ``ensemble.failed`` entry naming
                its type.
        """
        return self._audited(offer).run

    def record(self, offer: Offer) -> EnsembleRecord:
        """Run the Ensemble on ``offer`` as :meth:`run` does, and answer the stored run.

        Raises:
            RuntimeError: No repository is wired; nothing was run.
            Exception: As :meth:`run`.
        """
        if self._runs is None:
            raise RuntimeError("the Ensemble has no repository to store its runs in")
        stored = self._audited(offer).record
        if stored is None:  # pragma: no cover - a wired repository always answers a record
            raise RuntimeError("the Ensemble run was not stored")
        return stored

    def planned_calls(self, offer: Offer) -> tuple[PlannedCall, ...]:
        """The seven calls a run on ``offer`` would make: their roles, messages and schemas.

        Three adapter calls, three extractor calls and one Judge call; the baseline CV stands
        in for each candidate. No model is called and nothing is audited.

        Raises:
            OfferNotHydrated: The Offer's full text is missing.
            OfferNotScored: The Offer has no Score.
            NoCvImported: No CV is imported.
            StoreError: The Score, the CV or the claims' flags could not be read.
        """
        from propulse.ensemble.prompting import adapter_messages, judge_messages

        inputs = self._source.inputs_of(offer)
        compiled = self._graph()
        baseline = inputs.cv_document
        adapters = [
            PlannedCall(
                adapter.role,
                tuple(adapter_messages(compiled.templates[adapter], inputs)),
                CvDocument,
            )
            for adapter in EnsembleAdapter
        ]
        extracted = tuple(self._source.extractor_messages(inputs, baseline))
        extractors = [
            PlannedCall(LlmRole.CLAIM_EXTRACTOR, extracted, ClaimExtraction)
            for _ in EnsembleAdapter
        ]
        judged = judge_messages(compiled.judge, inputs, dict.fromkeys(EnsembleAdapter, baseline))
        judge = PlannedCall(LlmRole.JUDGE, tuple(judged), JudgeDecision)
        return (*adapters, *extractors, judge)

    def _audited(self, offer: Offer) -> _Outcome:
        inputs = events.audited_inputs(offer, self._source.inputs_of)
        try:
            return self._run(offer, inputs)
        except Exception as err:  # audited, then raised to the caller unchanged
            events.emit_failed(offer, err)
            raise

    def _run(self, offer: Offer, inputs: AdaptInputs) -> _Outcome:
        """Run the graph on ``inputs``; every call it started has ended when it returns."""
        from propulse.ensemble.graph import RunScope, run_graph  # LangGraph: first run only
        from propulse.ensemble.prompting import adapter_messages, judge_messages

        compiled = self._graph()
        digest = inputs.input_hash()
        run_keys = {
            adapter: ensemble_run_key(adapter, offer.id, digest, self._config)
            for adapter in EnsembleAdapter
        }
        gate_run_keys = {
            adapter: ensemble_gate_run_key(adapter, offer.id, digest, self._config)
            for adapter in EnsembleAdapter
        }
        judge_key = judge_run_key(offer.id, digest, self._config)
        messages = {
            adapter: adapter_messages(compiled.templates[adapter], inputs)
            for adapter in EnsembleAdapter
        }

        shown: list[tuple[EnsembleAdapter, ...]] = []

        def judge(survivors: Mapping[EnsembleAdapter, CvDocument]) -> JudgeDecision:
            """The Judge's one call, through the gateway, within the ``JUDGE`` budget.

            The survivors are shown in a rotation derived from the Judge's run key, recorded.
            """
            order = judge_order(tuple(survivors), judge_key)
            shown.append(order)
            composed = judge_messages(compiled.judge, inputs, {a: survivors[a] for a in order})
            return self._gateway.complete(
                LlmRole.JUDGE, composed, JudgeDecision, self._judge_budget, run_key=judge_key
            )

        started = self._clock()
        events.emit_started(offer, digest, self._config, len(EnsembleAdapter))
        pool = ThreadPoolExecutor(
            max_workers=len(EnsembleAdapter), thread_name_prefix=WORKER_PREFIX
        )
        try:
            scope = RunScope(
                inputs=inputs,
                messages=messages,
                run_keys=run_keys,
                budgets=self._budgets,
                generate=self._generate,
                gate=self._gate,
                gate_run_keys=gate_run_keys,
                gate_budget_s=self._gate_budget,
                pool=pool,
                clock=self._clock,
                judge=judge,
            )
            outcome = run_graph(compiled.graph, scope)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)  # a timed-out call ends at its deadline
        if shown and outcome.survivors:
            outcome = outcome.model_copy(update={"judge_order": shown[0]})
        events.emit_nodes(offer, outcome, run_keys, gate_run_keys, digest)
        stored = self._store(offer, outcome, digest)
        if stored is not None:  # what the Judge decided is audited once it is stored
            events.emit_judged(offer, stored, judge_key, digest)
        elapsed = max(0, round((self._clock() - started) * _MS_PER_S))
        run_id = None if stored is None else stored.id
        events.emit_completed(offer, outcome, digest, elapsed, run_id=run_id)
        return _Outcome(outcome, stored)

    def _store(self, offer: Offer, run: EnsembleRun, digest: str) -> EnsembleRecord | None:
        """The run, stored in one unit of work; ``None`` without a repository."""
        if self._runs is None:
            return None
        run_key = ensemble_run_key_of(offer.id, digest, self._config)
        new = record_of(run, offer_id=offer.id, run_key=run_key, config_version=self._config)
        return self._runs.add(new)

    def _generate(
        self,
        inputs: AdaptInputs,
        messages: list[ChatMessage],
        run_key: str,
        role: LlmRole,
        budget_s: float,
    ) -> CvDocument:
        """One adapter call through the port, as ``role``, within ``budget_s``."""
        return self._source.generate_candidate(
            inputs, messages, run_key, role=role, budget_s=budget_s
        )

    def _gate(
        self, inputs: AdaptInputs, candidate: CvDocument, run_key: str, budget_s: float
    ) -> GatedAttempt:
        """One candidate gated through the port, its extractor call within ``budget_s``."""
        return self._source.gate(inputs, candidate, run_key, budget_s=budget_s)

    def _graph(self) -> _Compiled:
        """The compiled graph, each adapter's template and the Judge's, built once."""
        with self._lock:
            if self._compiled is None:
                from propulse.ensemble.graph import NodeSpec, build_graph
                from propulse.ensemble.prompting import build_judge_template, build_template

                specs = [
                    NodeSpec(adapter, self.node_timeout_s(adapter), self.gate_timeout_s())
                    for adapter in EnsembleAdapter
                ]
                templates = {
                    adapter: build_template(self._prompts[adapter]) for adapter in EnsembleAdapter
                }
                self._compiled = _Compiled(
                    graph=build_graph(specs, self.judge_timeout_s()),
                    templates=templates,
                    judge=build_judge_template(self._judge_prompt),
                )
            return self._compiled
