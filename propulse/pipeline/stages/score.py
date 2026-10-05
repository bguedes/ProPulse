"""The Scorer stage (FR-2): an Offer, Bruno's criteria and his CV profile to a persisted Score.

The model, through the gateway under role ``SCORER``, answers a :class:`ScorerOutput`; the fixed
rules of :mod:`propulse.domain.scoring` are then applied (the language cap, the target
language). Each run is addressed by its run key (AD-8): an ``ok`` result already stored under
the same key is returned without a model call, and a zero-cost cache hit is recorded, unless the
caller forces a new run.

An Offer with too little text to score (:func:`propulse.domain.scorable.has_insufficient_text`,
quick fix QF-2) is never sent to the model, forced or not, and needs neither criteria nor a CV:
the result is ``skipped`` with the reason ``insufficient_text``, no Score is written, and an
``offer.score_skipped`` entry records the reason, the measured length and the floor, never the
text.

Preconditions raise before any call: :class:`CriteriaMissing` without criteria,
:class:`NoCvImported` without a CV. Everything after them returns a
:class:`~propulse.pipeline.results.ScoreResult`: ``degraded`` when the cost cap refused the
call, ``failed`` when the model or the store did, or anything else went wrong unexpectedly.
Each outcome is emitted; the rationale goes to the audit ``detail`` only, never to stdout. A
cache hit the ledger cannot record still returns the stored Score; the missed record is emitted
as ``offer.cache_hit_unrecorded``. A cached Score that judged another text than the Offer's
current one (a row stored before quick fix QF-2, on an Offer since described) is not reused.
"""

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from propulse import observability
from propulse.domain.components import Component
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.inputs import InputVersion
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.run_keys import config_version, forced_run_key
from propulse.domain.scorable import (
    INSUFFICIENT_TEXT,
    MIN_SCORABLE_CHARS,
    has_insufficient_text,
    scorable_length,
    score_matches_text,
    text_hash,
)
from propulse.domain.scoring import (
    CriteriaVersion,
    NewOfferScore,
    OfferScore,
    ScoreInputs,
    ScorerOutput,
    apply_rules,
    run_key,
)
from propulse.pipeline.results import ScoreResult
from propulse.ports.cost import CostLedger
from propulse.ports.errors import (
    CostCapExceeded,
    CriteriaMissing,
    LlmError,
    NoCvImported,
    StoreError,
)
from propulse.ports.inputs import InputsRepository
from propulse.ports.llm import LLMGateway
from propulse.ports.scoring import CriteriaRepository, ScoreRepository

PROMPT_PATH: Final = Path(__file__).resolve().parents[1] / "prompts" / "score.md"
ROLE: Final = LlmRole.SCORER
SCORED_EVENT: Final = "offer.scored"
FAILED_EVENT: Final = "offer.score_failed"
SKIPPED_EVENT: Final = "offer.score_skipped"
"""One event, two reasons, always named by the payload's ``reason`` key.

- ``insufficient_text`` (:data:`SKIPPED_INSUFFICIENT_TEXT`): emitted here, by the stage, for an
  Offer with too little text to score; the payload adds ``length`` and ``floor``.
- ``missing_precondition`` (:data:`SKIPPED_MISSING_PRECONDITION`): emitted by the scoring worker
  when the criteria or the CV are missing; the payload adds ``error_type``.
"""
SKIPPED_INSUFFICIENT_TEXT: Final = INSUFFICIENT_TEXT
SKIPPED_MISSING_PRECONDITION: Final = "missing_precondition"
STATUS_CACHE_HIT: Final = "cache_hit"
NO_CV: Final = "no CV is imported yet: run `uv run python -m companion cv import`"
STORE_FAILED: Final = "the Score could not be read or written: check the app's output"
UNEXPECTED_FAILED: Final = "the Offer could not be scored: check the app's output"
CACHE_HIT_UNRECORDED_EVENT: Final = "offer.cache_hit_unrecorded"
_MS_PER_S: Final = 1000

type Score = ScoreResult[OfferScore]


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read the versioned prompt file."""
    return path.read_text(encoding="utf-8")


def _new_nonce() -> str:
    return str(uuid7())


class ScoreStage:
    """Scores one Offer at a time; see the module docstring."""

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        criteria: CriteriaRepository,
        inputs: InputsRepository,
        scores: ScoreRepository,
        ledger: CostLedger,
        call_budget_s: float,
        chain_version: str,
        prompt: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        nonce: Callable[[], str] = _new_nonce,
    ) -> None:
        """Wire the stage.

        Args:
            gateway: The one door to the models.
            criteria: Bruno's versioned criteria.
            inputs: The versioned CV inputs, for the profile.
            scores: The append-only Scores.
            ledger: The cost ledger, for cache hits.
            call_budget_s: The budget of the gateway call, in seconds, from the SCORER chain.
            chain_version: The short hash of the SCORER chain's rows, from the composition root.
            prompt: The system prompt; ``pipeline/prompts/score.md`` by default.
            clock: A monotonic clock in seconds, for the duration.
            nonce: A fresh string per forced run, so a forced run key is new.
        """
        self._gateway = gateway
        self._criteria = criteria
        self._inputs = inputs
        self._scores = scores
        self._ledger = ledger
        self._budget = call_budget_s
        self._prompt = load_prompt() if prompt is None else prompt
        self._config = config_version(short_hash(self._prompt), chain_version)
        self._clock = clock
        self._nonce = nonce
        self._lock = threading.Lock()

    @property
    def prompt_version(self) -> str:
        """The short hash of the prompt text."""
        return short_hash(self._prompt)

    @property
    def config_version(self) -> str:
        """The short hash of the prompt version and the SCORER chain's rows."""
        return self._config

    def run(self, offer: Offer, *, force: bool = False) -> Score:
        """Score ``offer``; one run at a time in this process.

        Args:
            offer: The Offer.
            force: Call the model even when these inputs were already scored.

        Returns:
            ``ok`` with the Score; ``skipped`` (reason ``insufficient_text``) when the Offer
            has too little text to score, before any precondition and without a model call;
            ``degraded`` when the cost cap refused the call; ``failed`` when the model or the
            store failed. The Offer then stays unscored.

        Raises:
            CriteriaMissing: No criteria are stored; nothing was called.
            NoCvImported: No CV is imported; nothing was called.
            StoreError: The criteria or the CV could not be read.
        """
        with self._lock:
            if has_insufficient_text(offer):
                return self._skipped(offer)
            criteria = self._criteria.current()
            if criteria is None:
                raise CriteriaMissing
            cv = self._inputs.current()
            if cv is None:
                raise NoCvImported(NO_CV)
            return self._run(offer, criteria, cv, force=force)

    def _run(
        self, offer: Offer, criteria: CriteriaVersion, cv: InputVersion, *, force: bool
    ) -> Score:
        started = self._clock()
        inputs = ScoreInputs.of(offer, criteria_version=criteria.version, cv_version=cv.version)
        digest = inputs.input_hash()
        key = run_key(offer.id, digest, self._config)
        try:
            cached = self._scores.latest_cached(key)
            if cached is not None and not force and score_matches_text(offer, cached.text_hash):
                self._record_cache_hit(offer, key, cached.run_key)
                self._emit_scored(cached, key, digest, started, cache_hit=True)
                return ScoreResult(
                    status="ok",
                    run_key=key,
                    duration_ms=self._elapsed_ms(started),
                    artifact=cached,
                    cache_hit=True,
                )
            this_run = key if cached is None else forced_run_key(key, self._nonce())
            output = self._gateway.complete(
                ROLE,
                self._messages(offer, criteria, cv),
                ScorerOutput,
                self._budget,
                run_key=this_run,
            )
            verdict = apply_rules(output, criteria.criteria)
            stored = self._scores.add(
                NewOfferScore(
                    run_key=this_run,
                    cache_key=key,
                    offer_id=offer.id,
                    score=verdict.score,
                    rationale=verdict.rationale,
                    matched=output.matched,
                    missed=output.missed,
                    required_languages=verdict.required_languages,
                    target_language=verdict.target_language,
                    prompt_version=self.prompt_version,
                    criteria_version=criteria.version,
                    cv_version=cv.version,
                    text_hash=text_hash(offer),
                )
            )
        except CostCapExceeded as err:
            return self._failed(offer, key, digest, started, "degraded", str(err), err)
        except LlmError as err:
            return self._failed(offer, key, digest, started, "failed", str(err), err)
        except StoreError as err:
            return self._failed(offer, key, digest, started, "failed", STORE_FAILED, err)
        except Exception as err:  # never crosses the StageResult boundary; type name only
            return self._failed(offer, key, digest, started, "failed", UNEXPECTED_FAILED, err)
        self._emit_scored(stored, stored.run_key, digest, started, cache_hit=False)
        return ScoreResult(
            status="ok",
            run_key=stored.run_key,
            duration_ms=self._elapsed_ms(started),
            artifact=stored,
        )

    def _skipped(self, offer: Offer) -> Score:
        """The ``skipped`` result of a thin Offer, after its audit entry; nothing is called."""
        started = self._clock()
        observability.emit(
            SKIPPED_EVENT,
            component=Component.SCORER,
            offer_id=offer.id,
            status="skipped",
            payload={
                "reason": INSUFFICIENT_TEXT,
                "length": scorable_length(offer),
                "floor": MIN_SCORABLE_CHARS,
            },
        )
        return ScoreResult(
            status="skipped", reason=INSUFFICIENT_TEXT, duration_ms=self._elapsed_ms(started)
        )

    def _record_cache_hit(self, offer: Offer, key: str, original: str) -> None:
        """Record the zero-cost cache hit; a ledger failure is emitted, never raised.

        The stored Score is valid whatever the ledger does, so it is still returned.
        """
        try:
            self._ledger.record_cache_hit(ROLE.value, key, original)
        except Exception as err:  # the hit costs nothing: losing its record loses no spend
            observability.emit(
                CACHE_HIT_UNRECORDED_EVENT,
                component=Component.SCORER,
                level="warning",
                offer_id=offer.id,
                run_key=key,
                payload=observability.describe_error(err),
            )

    def _messages(
        self, offer: Offer, criteria: CriteriaVersion, cv: InputVersion
    ) -> list[ChatMessage]:
        """The system prompt, then one JSON user turn; the CV's languages and location stay out."""
        profile = cv.profile
        latest = profile.latest_role
        content = {
            "offer": {
                "title": offer.title,
                "company": offer.company,
                "location": offer.location,
                "snippet": offer.snippet,
                "description": offer.description,
            },
            "criteria": criteria.criteria.model_dump(mode="json"),
            "profile": {
                "skills": list(profile.skills),
                "latest_role": None if latest is None else latest.model_dump(mode="json"),
            },
        }
        return [
            ChatMessage(role="system", content=self._prompt),
            ChatMessage(
                role="user", content=json.dumps(content, ensure_ascii=False, sort_keys=True)
            ),
        ]

    def _emit_scored(
        self, score: OfferScore, key: str, digest: str, started: float, *, cache_hit: bool
    ) -> None:
        observability.emit(
            SCORED_EVENT,
            component=Component.SCORER,
            offer_id=score.offer_id,
            run_key=key,
            input_hash=digest,
            output_hash=short_hash(score.model_dump_json()),
            status=STATUS_CACHE_HIT if cache_hit else "ok",
            duration_ms=self._elapsed_ms(started),
            payload={
                "score": score.score,
                "score_band": score.band,
                "target_language": score.target_language,
                "prompt_version": score.prompt_version,
                "criteria_version": score.criteria_version,
                "cv_version": score.cv_version,
                "stored_run_key": score.run_key,
            },
            detail={
                "rationale": score.rationale,
                "matched": list(score.matched),
                "missed": list(score.missed),
                "required_languages": list(score.required_languages),
            },
        )

    def _failed(
        self,
        offer: Offer,
        key: str,
        digest: str,
        started: float,
        status: str,
        reason: str,
        error: Exception,
    ) -> Score:
        observability.emit(
            FAILED_EVENT,
            component=Component.SCORER,
            level="warning" if status == "degraded" else "error",
            offer_id=offer.id,
            run_key=key,
            input_hash=digest,
            status=status,
            duration_ms=self._elapsed_ms(started),
            payload=observability.describe_error(error),
        )
        return ScoreResult(
            status="degraded" if status == "degraded" else "failed",
            reason=reason,
            run_key=key,
            duration_ms=self._elapsed_ms(started),
        )

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))
