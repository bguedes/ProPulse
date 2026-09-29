"""The CV adaptation stage of the thin slice (story 3.1): one Offer, one CV, one prompt.

The model, through the gateway under role ``CV_ADAPTER``, rewrites Bruno's current CV in the
Offer's ``target_language``, reordered and rephrased toward the Offer, inventing nothing; the
source header is put back verbatim. Each run is addressed by its run key (AD-8): an ``ok``
result already stored under the same key is returned without a model call, and a zero-cost
cache hit is recorded, unless the caller forces a new run.

Preconditions raise before any call, each after an ``offer.adapt_skipped`` entry:
:class:`OfferNotHydrated` without the Offer's full text, :class:`OfferNotScored` without a
Score (so without ``target_language``), :class:`NoCvImported` without a CV. Everything after
them returns a :class:`StageResult`: ``degraded`` when the cost cap refused the call,
``failed`` when the model or the store did. Entries carry run keys and hashes only; the CV
never reaches an entry or stdout.

This slice is replaced by story 3.6, which adds the claim, tone and language gates.
"""

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import (
    Adaptation,
    AdaptInputs,
    NewAdaptation,
    is_hydrated,
    keep_header,
    run_key,
)
from propulse.domain.components import Component
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.inputs import InputVersion
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.run_keys import config_version, forced_run_key
from propulse.pipeline.results import StageResult
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.cost import CostLedger
from propulse.ports.errors import (
    AdaptationError,
    CostCapExceeded,
    LlmError,
    NoCvImported,
    OfferNotHydrated,
    OfferNotScored,
    StoreError,
)
from propulse.ports.inputs import InputsRepository
from propulse.ports.llm import LLMGateway
from propulse.ports.scoring import ScoreRepository

PROMPT_PATH: Final = Path(__file__).resolve().parents[1] / "prompts" / "adapt.md"
ROLE: Final = LlmRole.CV_ADAPTER
ADAPTED_EVENT: Final = "offer.adapted"
FAILED_EVENT: Final = "offer.adapt_failed"
SKIPPED_EVENT: Final = "offer.adapt_skipped"
STATUS_CACHE_HIT: Final = "cache_hit"
NO_CV: Final = "no CV is imported yet: run `uv run python -m companion cv import`"
STORE_FAILED: Final = "the adaptation could not be read or written: check the app's output"
SKIP_CODES: Final[dict[type[Exception], str]] = {
    OfferNotHydrated: "offer_not_hydrated",
    OfferNotScored: "offer_not_scored",
    NoCvImported: "no_cv_imported",
}
_MS_PER_S: Final = 1000
OFFER_TAG: Final = "offer"
LANGUAGE_TAG: Final = "target_language"
CV_TAG: Final = "cv"
_ESCAPED_LT: Final = "\\u003c"

type Adapted = StageResult[Adaptation]


def _json_block(value: object) -> str:
    """``value`` as JSON whose ``<`` are escaped, so it cannot forge a delimiter."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", _ESCAPED_LT)


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read the versioned prompt file."""
    return path.read_text(encoding="utf-8")


def _new_nonce() -> str:
    return str(uuid7())


def cv_hash(document: CvDocument) -> str:
    """The short hash of a CV's canonical JSON: what entries carry instead of the CV."""
    return short_hash(document.model_dump_json())


class AdaptStage:
    """Adapts the current CV to one Offer at a time; see the module docstring."""

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        inputs: InputsRepository,
        scores: ScoreRepository,
        adaptations: AdaptationRepository,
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
            inputs: The versioned CV inputs.
            scores: The Scores, for each Offer's ``target_language``.
            adaptations: The append-only adaptations.
            ledger: The cost ledger, for cache hits.
            call_budget_s: The budget of the gateway call, in seconds, from the CV_ADAPTER
                chain.
            chain_version: The short hash of the CV_ADAPTER chain's rows.
            prompt: The system prompt; ``pipeline/prompts/adapt.md`` by default.
            clock: A monotonic clock in seconds, for the duration.
            nonce: A fresh string per forced run, so a forced run key is new.
        """
        self._gateway = gateway
        self._inputs = inputs
        self._scores = scores
        self._adaptations = adaptations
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
        """The short hash of the prompt version and the CV_ADAPTER chain's rows."""
        return self._config

    def run(self, offer: Offer, *, force: bool = False) -> Adapted:
        """Adapt the current CV to ``offer``; one run at a time in this process.

        Args:
            offer: The Offer.
            force: Call the model even when these inputs were already adapted.

        Returns:
            ``ok`` with the adaptation; ``degraded`` when the cost cap refused the call;
            ``failed`` when the model or the store failed. Nothing is then stored.

        Raises:
            OfferNotHydrated: The Offer's full text is missing; nothing was called.
            OfferNotScored: The Offer has no Score; nothing was called.
            NoCvImported: No CV is imported; nothing was called.
            StoreError: The Score or the CV could not be read.
        """
        with self._lock:
            try:
                inputs = self._inputs_of(offer)
            except (AdaptationError, NoCvImported) as err:
                self._skipped(offer, err)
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
            return self._run(offer, inputs, force=force)

    def cache_key(self, offer: Offer) -> str:
        """The run key a run on ``offer`` would use now, before any force; nothing is called.

        It follows the Offer's text, its ``target_language``, the current CV and this stage's
        prompt and CV_ADAPTER chain, so an adaptation stored under another key is stale.

        Raises:
            OfferNotHydrated: The Offer's full text is missing.
            OfferNotScored: The Offer has no Score.
            NoCvImported: No CV is imported.
            StoreError: The Score or the CV could not be read.
        """
        return self._key(offer.id, self._inputs_of(offer).input_hash())

    def _key(self, offer_id: UUID, input_hash: str) -> str:
        return run_key(offer_id, input_hash, self._config)

    def _inputs_of(self, offer: Offer) -> AdaptInputs:
        """The run's inputs, once every precondition holds."""
        if not is_hydrated(offer):
            raise OfferNotHydrated(offer.display_no)
        score = self._scores.current([offer.id]).get(offer.id)
        if score is None:
            raise OfferNotScored(offer.display_no)
        cv: InputVersion | None = self._inputs.current()
        if cv is None:
            raise NoCvImported(NO_CV)
        return AdaptInputs.of(offer, target_language=score.target_language, cv=cv)

    def _run(self, offer: Offer, inputs: AdaptInputs, *, force: bool) -> Adapted:
        started = self._clock()
        digest = inputs.input_hash()
        key = self._key(offer.id, digest)
        try:
            cached = self._adaptations.latest_cached(key)
            if cached is not None and not force:
                self._ledger.record_cache_hit(ROLE.value, key, cached.run_key)
                self._emit_adapted(cached, key, digest, started, cache_hit=True)
                return StageResult(
                    status="ok",
                    run_key=key,
                    duration_ms=self._elapsed_ms(started),
                    artifact=cached,
                    cache_hit=True,
                )
            this_run = key if cached is None else forced_run_key(key, self._nonce())
            output = self._gateway.complete(
                ROLE, self._messages(inputs), CvDocument, self._budget, run_key=this_run
            )
            stored = self._adaptations.add(
                NewAdaptation(
                    run_key=this_run,
                    cache_key=key,
                    offer_id=offer.id,
                    cv_document=keep_header(output, inputs.cv_document),
                    target_language=inputs.target_language,
                    cv_version=inputs.cv_version,
                    prompt_version=self.prompt_version,
                )
            )
        except CostCapExceeded as err:
            return self._failed(offer, key, digest, started, "degraded", str(err), err)
        except LlmError as err:
            return self._failed(offer, key, digest, started, "failed", str(err), err)
        except StoreError as err:
            return self._failed(offer, key, digest, started, "failed", STORE_FAILED, err)
        self._emit_adapted(stored, stored.run_key, digest, started, cache_hit=False)
        return StageResult(
            status="ok",
            run_key=stored.run_key,
            duration_ms=self._elapsed_ms(started),
            artifact=stored,
        )

    def _messages(self, inputs: AdaptInputs) -> list[ChatMessage]:
        """The system prompt, then one user turn of three delimited blocks.

        The Offer and the CV are JSON inside ``<offer>`` and ``<cv>``; every ``<`` inside them is
        written as its JSON unicode escape, so a text can never close its block or open another.
        """
        offer = {
            "title": inputs.title,
            "company": inputs.company,
            "description": inputs.description,
        }
        blocks = (
            (OFFER_TAG, _json_block(offer)),
            (LANGUAGE_TAG, inputs.target_language),
            (CV_TAG, _json_block(inputs.cv_document.model_dump(mode="json"))),
        )
        content = "\n".join(f"<{tag}>\n{body}\n</{tag}>" for tag, body in blocks)
        return [
            ChatMessage(role="system", content=self._prompt),
            ChatMessage(role="user", content=content),
        ]

    def _emit_adapted(
        self, adaptation: Adaptation, key: str, digest: str, started: float, *, cache_hit: bool
    ) -> None:
        observability.emit(
            ADAPTED_EVENT,
            component=Component.CV_ADAPTER,
            offer_id=adaptation.offer_id,
            run_key=key,
            input_hash=digest,
            output_hash=cv_hash(adaptation.cv_document),
            status=STATUS_CACHE_HIT if cache_hit else "ok",
            duration_ms=self._elapsed_ms(started),
            payload={
                "target_language": adaptation.target_language,
                "cv_version": adaptation.cv_version,
                "prompt_version": adaptation.prompt_version,
                "stored_run_key": adaptation.run_key,
            },
        )

    def _skipped(self, offer: Offer, error: Exception) -> None:
        observability.emit(
            SKIPPED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            offer_id=offer.id,
            status=SKIP_CODES.get(type(error), type(error).__name__),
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
    ) -> Adapted:
        observability.emit(
            FAILED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning" if status == "degraded" else "error",
            offer_id=offer.id,
            run_key=key,
            input_hash=digest,
            status=status,
            duration_ms=self._elapsed_ms(started),
            payload=observability.describe_error(error),
        )
        return StageResult(
            status="degraded" if status == "degraded" else "failed",
            reason=reason,
            run_key=key,
            duration_ms=self._elapsed_ms(started),
        )

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))
