"""The CV adaptation stage: one Offer, one CV, gated by claims and tone (stories 3.1, 3.4, 3.5).

The model, through the gateway under role ``CV_ADAPTER``, rewrites Bruno's current CV in the
Offer's ``target_language``, reordered and rephrased toward the Offer, inventing nothing; the
source header is put back verbatim. Then the ``CLAIM_EXTRACTOR`` role pairs every
claim-bearing item of that output with the canonical claims it restates (schema-constrained,
extraction only), and the pure comparator :func:`propulse.domain.claim_diff.diff` checks the
pairing in both directions. The pure tone gate :func:`propulse.domain.tone.check_cv` checks the
same output against the three tone rules. An attempt passes when both gates pass, and a pass is
stored as the adaptation. A failure is retried, the adapter being told which items the claim
check rejected and which tone rules the text broke, up to :data:`MAX_ATTEMPTS` attempts. After
the last one, the last attempt that passed the claim check is stored as the adaptation with its
tone violations, exportable and shown flagged (also when a later attempt's call failed); when
none passed the claim check, the last attempt's ungated CV and its findings are stored as a
rejection, which is never exported, and the result is ``failed``, its reason naming the package
page that quotes the claims. A flagged result is never stored over a clean adaptation under the
same key: the rerun is then ``failed``, and the clean one stays current.

Each run is addressed by its run key (AD-8): a clean ``ok`` result already stored under the
same key is returned without a model call, and a zero-cost cache hit is recorded, unless the
caller forces a new run. A flagged one is not a cache hit: the next run is a forced one. The
configuration version folds in both prompts, both roles' chains, the comparator's version and
the tone gate's version.

Preconditions raise before any call, each after an ``offer.adapt_skipped`` entry:
:class:`OfferNotHydrated` without the Offer's full text, :class:`OfferNotScored` without a
Score (so without ``target_language``), :class:`NoCvImported` without a CV. Everything after
them returns a :class:`StageResult`: ``degraded`` when the cost cap refused a call, ``failed``
when a model or the store did (no rejection is then stored) or when every attempt failed the
gate. Entries carry run keys, hashes, counts and verdict or rule codes only; the CV and a
banned phrase never reach an entry or stdout.
"""

import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.adaptation import (
    Adaptation,
    AdaptInputs,
    NewAdaptation,
    NewRejection,
    is_hydrated,
    keep_header,
    run_key,
)
from propulse.domain.claim_diff import (
    COMPARATOR_VERSION,
    ClaimDiff,
    ClaimExtraction,
    diff,
    numbered_items,
)
from propulse.domain.claims import (
    ClaimSet,
    derive_claims,
    position_employers,
    required_fingerprints,
)
from propulse.domain.components import Component
from propulse.domain.cv import CvDocument
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.inputs import InputVersion
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.run_keys import KEY_SEPARATOR, forced_run_key
from propulse.domain.tone import TONE_VERSION, ToneVerdict, check_cv
from propulse.pipeline.results import StageResult
from propulse.ports.adaptation import AdaptationRepository, RejectionRepository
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

PROMPTS: Final = Path(__file__).resolve().parents[1] / "prompts"
PROMPT_PATH: Final = PROMPTS / "adapt.md"
EXTRACT_PROMPT_PATH: Final = PROMPTS / "extract_claims.md"
ROLE: Final = LlmRole.CV_ADAPTER
EXTRACTOR_ROLE: Final = LlmRole.CLAIM_EXTRACTOR
MAX_ATTEMPTS: Final = 3
ADAPTED_EVENT: Final = "offer.adapted"
FAILED_EVENT: Final = "offer.adapt_failed"
SKIPPED_EVENT: Final = "offer.adapt_skipped"
CHECK_FAILED_EVENT: Final = "offer.claim_check_failed"
TONE_FAILED_EVENT: Final = "offer.tone_check_failed"
ATTEMPT_FAILED_EVENT: Final = "offer.adapt_attempt_failed"
STATUS_TONE_FLAGGED: Final = "tone_flagged"
REJECTED_EVENT: Final = "offer.adapt_rejected"
STATUS_CACHE_HIT: Final = "cache_hit"
STATUS_REJECTED: Final = "rejected"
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
ITEMS_TAG: Final = "items"
CANONICAL_TAG: Final = "canonical"
REJECTED_TAG: Final = "rejected"
FEEDBACK_INTRO: Final = (
    "Your adapted CV failed the claim check or the tone check. The `<rejected>` block lists, as "
    "JSON, each item that restates no fact of the CV (`fabrications`, with the reason), each "
    "fact you must keep but dropped (`dropped`) and each tone rule the text broke (`tone`, with "
    "the rule, the phrase or bullet, and what is wrong). Answer with the whole adapted CV again, "
    "following every rule: remove or correct each fabricated item, keep each dropped fact, state "
    "numbers exactly as the CV does, and fix each tone violation."
)
_ESCAPED_LT: Final = "\\u003c"

type Adapted = StageResult[Adaptation]
type PageUrl = Callable[[int], str]


def _json_block(value: object) -> str:
    """``value`` as JSON whose ``<`` are escaped, so it cannot forge a delimiter."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", _ESCAPED_LT)


def _blocks(*blocks: tuple[str, str]) -> str:
    return "\n".join(f"<{tag}>\n{body}\n</{tag}>" for tag, body in blocks)


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read a versioned prompt file; the adapter's by default."""
    return path.read_text(encoding="utf-8")


def _new_nonce() -> str:
    return str(uuid7())


def _relative_page(display_no: int) -> str:
    return f"/offers/{display_no}/package"


def cv_hash(document: CvDocument) -> str:
    """The short hash of a CV's canonical JSON: what entries carry instead of the CV."""
    return short_hash(document.model_dump_json())


def rejected_reason(display_no: int, page: str, *, earlier_pass: bool = False) -> str:
    """The reason of a run whose every attempt failed the gate: it names the page, no claim.

    Args:
        display_no: The Offer's number.
        page: Its package page.
        earlier_pass: A passed adaptation already exists under the same key (a forced rerun):
            it stays current, and the page shows it rather than the rejection.
    """
    if earlier_pass:
        return (
            f"Offer #{display_no}'s forced rerun failed the claim check {MAX_ATTEMPTS} times "
            f"and was not stored for export; the earlier passed adaptation stays current: {page}"
        )
    return (
        f"Offer #{display_no}'s adapted CV failed the claim check {MAX_ATTEMPTS} times and "
        f"cannot be exported: the rejected claims are quoted at {page}"
    )


def tone_kept_reason(display_no: int, page: str) -> str:
    """The reason of a rerun that still broke the tone rules: it names the page, no phrase."""
    return (
        f"Offer #{display_no}'s rerun still broke the tone rules and was not stored; the "
        f"earlier clean adaptation stays current: {page}"
    )


@dataclass(frozen=True)
class _Gated:
    """One attempt's output, its header restored, and both gates' verdicts on it."""

    output: CvDocument
    verdict: ClaimDiff
    tone: ToneVerdict

    @property
    def passed(self) -> bool:
        """Whether the attempt passed the claim check and the tone gate."""
        return self.verdict.passed and self.tone.passed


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
        page_url: PageUrl = _relative_page,
        clock: Callable[[], float] = time.monotonic,
        nonce: Callable[[], str] = _new_nonce,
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
        self._config = short_hash(
            KEY_SEPARATOR.join(
                (
                    short_hash(self._prompt),
                    chain_version,
                    short_hash(self._extract_prompt),
                    extractor_chain_version,
                    COMPARATOR_VERSION,
                    TONE_VERSION,
                )
            )
        )
        self._page_url = page_url
        self._clock = clock
        self._nonce = nonce
        self._lock = threading.Lock()

    @property
    def prompt_version(self) -> str:
        """The short hash of the adapter's prompt text."""
        return short_hash(self._prompt)

    @property
    def config_version(self) -> str:
        """The short hash of both prompts, both chains, the comparator's and the tone gate's."""
        return self._config

    def run(self, offer: Offer, *, force: bool = False) -> Adapted:
        """Adapt the current CV to ``offer``; one run at a time in this process.

        Args:
            offer: The Offer.
            force: Call the model even when these inputs were already adapted.

        Returns:
            ``ok`` with the gated adaptation, carrying its tone violations when no attempt
            passed the tone gate; ``degraded`` when the cost cap refused a call; ``failed`` when
            a model or the store failed, nothing being stored, or when every attempt failed the
            claim gate, a rejection being stored.

        Raises:
            OfferNotHydrated: The Offer's full text is missing; nothing was called.
            OfferNotScored: The Offer has no Score; nothing was called.
            NoCvImported: No CV is imported; nothing was called.
            StoreError: The Score, the CV or the claims' flags could not be read.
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

        It follows the Offer's text, its ``target_language``, the current CV, the required
        claims, both prompts, both chains, the comparator and the tone gate
        (:data:`~propulse.domain.tone.TONE_VERSION`), so an adaptation stored under another key
        is stale.

        Raises:
            OfferNotHydrated: The Offer's full text is missing.
            OfferNotScored: The Offer has no Score.
            NoCvImported: No CV is imported.
            StoreError: The Score, the CV or the claims' flags could not be read.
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
        required = required_fingerprints(cv.claim_set, self._inputs.requirements())
        return AdaptInputs.of(
            offer, target_language=score.target_language, cv=cv, required_claims=required
        )

    def _run(self, offer: Offer, inputs: AdaptInputs, *, force: bool) -> Adapted:
        started = self._clock()
        digest = inputs.input_hash()
        key = self._key(offer.id, digest)
        try:
            cached = self._adaptations.latest_cached(key)
            clean = cached is not None and not cached.tone_violations
            if clean and cached is not None and not force:
                return self._cache_hit(cached, key, digest, started)
            ran_before = cached is not None or self._rejections.latest_cached(key) is not None
            this_run = forced_run_key(key, self._nonce()) if ran_before else key
            gated = self._attempts(offer, inputs, this_run, digest)
            if not gated.verdict.passed:
                self._rejections.add(self._rejection(offer, inputs, gated, this_run, key))
                return self._rejected(
                    offer, gated, this_run, digest, started, earlier_pass=cached is not None
                )
            if clean and not gated.tone.passed:
                return self._tone_kept_clean(offer, gated, this_run, digest, started)
            stored = self._adaptations.add(self._adaptation(offer, inputs, gated, this_run, key))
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

    def _cache_hit(self, cached: Adaptation, key: str, digest: str, started: float) -> Adapted:
        self._ledger.record_cache_hit(ROLE.value, key, cached.run_key)
        self._emit_adapted(cached, key, digest, started, cache_hit=True)
        return StageResult(
            status="ok",
            run_key=key,
            duration_ms=self._elapsed_ms(started),
            artifact=cached,
            cache_hit=True,
        )

    def _attempts(self, offer: Offer, inputs: AdaptInputs, this_run: str, digest: str) -> _Gated:
        """Adapt and gate up to :data:`MAX_ATTEMPTS` times.

        Returns:
            The first attempt that passed both gates; else the last that passed the claim
            check, its tone violations kept, also when a later attempt's call failed; else the
            last attempt.

        Raises:
            CostCapExceeded: The cost cap refused a call before any attempt passed the claims.
            LlmError: A model call failed before any attempt passed the claims.
        """
        messages = self._messages(inputs)
        claim_clean: _Gated | None = None
        attempt = 1
        while True:
            try:
                gated = self._attempt(inputs, messages, this_run)
            except (CostCapExceeded, LlmError) as err:
                if claim_clean is None:
                    raise
                self._emit_attempt_failed(offer, this_run, digest, attempt, err)
                return claim_clean
            if gated.passed:
                return gated
            if gated.verdict.passed:
                claim_clean = gated
            else:
                self._emit_check_failed(offer, gated, this_run, digest, attempt)
            if not gated.tone.passed:
                self._emit_tone_failed(offer, gated, this_run, digest, attempt)
            if attempt >= MAX_ATTEMPTS:
                return gated if claim_clean is None else claim_clean
            messages = [*messages, *self._feedback(gated)]
            attempt += 1

    def _attempt(self, inputs: AdaptInputs, messages: list[ChatMessage], this_run: str) -> _Gated:
        """One adapter call, one extractor call, and the comparator's verdict.

        Raises:
            CostCapExceeded: The cost cap refused a call.
            LlmError: A model call failed.
        """
        output = self._gateway.complete(ROLE, messages, CvDocument, self._budget, run_key=this_run)
        restored = keep_header(output, inputs.cv_document)
        canonical = derive_claims(inputs.cv_document)
        extraction = self._gateway.complete(
            EXTRACTOR_ROLE,
            self._extract_messages(canonical, restored),
            ClaimExtraction,
            self._extractor_budget,
            run_key=this_run,
        )
        verdict = diff(
            canonical,
            inputs.required_claims,
            restored,
            extraction,
            employers=position_employers(inputs.cv_document),
        )
        return _Gated(restored, verdict, check_cv(restored))

    def _adaptation(
        self, offer: Offer, inputs: AdaptInputs, gated: _Gated, this_run: str, key: str
    ) -> NewAdaptation:
        return NewAdaptation(
            run_key=this_run,
            cache_key=key,
            offer_id=offer.id,
            cv_document=gated.output,
            target_language=inputs.target_language,
            cv_version=inputs.cv_version,
            prompt_version=self.prompt_version,
            tone_violations=gated.tone.violations,
        )

    def _rejection(
        self, offer: Offer, inputs: AdaptInputs, gated: _Gated, this_run: str, key: str
    ) -> NewRejection:
        return NewRejection(
            run_key=this_run,
            cache_key=key,
            offer_id=offer.id,
            cv_document=gated.output,
            findings=gated.verdict.fabrications,
            drops=gated.verdict.drops,
            target_language=inputs.target_language,
            cv_version=inputs.cv_version,
            prompt_version=self.prompt_version,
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
        content = _blocks(
            (OFFER_TAG, _json_block(offer)),
            (LANGUAGE_TAG, inputs.target_language),
            (CV_TAG, _json_block(inputs.cv_document.model_dump(mode="json"))),
        )
        return [
            ChatMessage(role="system", content=self._prompt),
            ChatMessage(role="user", content=content),
        ]

    def _feedback(self, gated: _Gated) -> list[ChatMessage]:
        """The adapter's rejected answer, then a user turn naming each rejected item and rule."""
        rejected = {
            "fabrications": [
                {"kind": finding.kind.value, "text": finding.text, "reason": finding.reason}
                for finding in gated.verdict.fabrications
            ],
            "dropped": [
                {"kind": claim.kind.value, "text": claim.text} for claim in gated.verdict.drops
            ],
            "tone": [
                {"rule": item.rule.value, "phrase": item.phrase, "detail": item.detail}
                for item in gated.tone.violations
            ],
        }
        return [
            ChatMessage(role="assistant", content=gated.output.model_dump_json()),
            ChatMessage(
                role="user",
                content=f"{FEEDBACK_INTRO}\n{_blocks((REJECTED_TAG, _json_block(rejected)))}",
            ),
        ]

    def _extract_messages(self, canonical: ClaimSet, output: CvDocument) -> list[ChatMessage]:
        """The extractor's system prompt, then the canonical claims and the numbered items."""
        items = numbered_items(output)
        claims = [
            {"fingerprint": claim.fingerprint, "kind": claim.kind.value, "text": claim.text}
            for claim in canonical.claims
        ]
        content = _blocks(
            (CANONICAL_TAG, _json_block(claims)),
            (ITEMS_TAG, _json_block([item.model_dump(mode="json") for item in items])),
        )
        return [
            ChatMessage(role="system", content=self._extract_prompt),
            ChatMessage(role="user", content=content),
        ]

    def _verdict_payload(self, verdict: ClaimDiff) -> dict[str, int | tuple[str, ...]]:
        """Counts, verdict codes and the dropped fingerprints; never a claim's text."""
        return {
            "fabrications": len(verdict.fabrications),
            "drops": len(verdict.drops),
            **verdict.reason_counts(),
            "dropped_fingerprints": tuple(claim.fingerprint for claim in verdict.drops),
        }

    def _emit_check_failed(
        self, offer: Offer, gated: _Gated, this_run: str, digest: str, attempt: int
    ) -> None:
        observability.emit(
            CHECK_FAILED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            offer_id=offer.id,
            run_key=this_run,
            input_hash=digest,
            output_hash=cv_hash(gated.output),
            status="failed",
            payload={"attempt": attempt, **self._verdict_payload(gated.verdict)},
        )

    def _emit_tone_failed(
        self, offer: Offer, gated: _Gated, this_run: str, digest: str, attempt: int
    ) -> None:
        """One failed tone check: its counts per rule code, never a phrase or a bullet."""
        observability.emit(
            TONE_FAILED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            offer_id=offer.id,
            run_key=this_run,
            input_hash=digest,
            output_hash=cv_hash(gated.output),
            status="failed",
            payload={
                "attempt": attempt,
                "violations": len(gated.tone.violations),
                **gated.tone.rule_counts(),
            },
        )

    def _emit_attempt_failed(
        self, offer: Offer, this_run: str, digest: str, attempt: int, error: Exception
    ) -> None:
        """A call failed on a retry after a claim-clean attempt, which is kept flagged."""
        observability.emit(
            ATTEMPT_FAILED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            offer_id=offer.id,
            run_key=this_run,
            input_hash=digest,
            status="degraded" if isinstance(error, CostCapExceeded) else "failed",
            payload={"attempt": attempt, **observability.describe_error(error)},
        )

    def _tone_kept_clean(
        self, offer: Offer, gated: _Gated, this_run: str, digest: str, started: float
    ) -> Adapted:
        """A rerun that still broke the tone rules over a clean adaptation: nothing stored."""
        observability.emit(
            REJECTED_EVENT,
            component=Component.CV_ADAPTER,
            level="warning",
            offer_id=offer.id,
            run_key=this_run,
            input_hash=digest,
            output_hash=cv_hash(gated.output),
            status=STATUS_TONE_FLAGGED,
            duration_ms=self._elapsed_ms(started),
            payload={
                "attempts": MAX_ATTEMPTS,
                "violations": len(gated.tone.violations),
                **gated.tone.rule_counts(),
            },
        )
        return StageResult(
            status="failed",
            reason=tone_kept_reason(offer.display_no, self._page_url(offer.display_no)),
            run_key=this_run,
            duration_ms=self._elapsed_ms(started),
        )

    def _rejected(
        self,
        offer: Offer,
        gated: _Gated,
        this_run: str,
        digest: str,
        started: float,
        *,
        earlier_pass: bool,
    ) -> Adapted:
        observability.emit(
            REJECTED_EVENT,
            component=Component.CV_ADAPTER,
            level="error",
            offer_id=offer.id,
            run_key=this_run,
            input_hash=digest,
            output_hash=cv_hash(gated.output),
            status=STATUS_REJECTED,
            duration_ms=self._elapsed_ms(started),
            payload={"attempts": MAX_ATTEMPTS, **self._verdict_payload(gated.verdict)},
        )
        return StageResult(
            status="failed",
            reason=rejected_reason(
                offer.display_no, self._page_url(offer.display_no), earlier_pass=earlier_pass
            ),
            run_key=this_run,
            duration_ms=self._elapsed_ms(started),
        )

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
                "tone_violations": len(adaptation.tone_violations),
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
