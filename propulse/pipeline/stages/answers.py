"""The answers stage (story 3.8): one draft per open question, gated on tone and language.

The fields are the ``open_question`` entries of the Offer's anticipated field list, from its
apply URL, else its listing URL; without one, the stage is ``ok`` at once, with no model call
and nothing stored. Otherwise one ``ANSWER_DRAFTER`` call, through the gateway, answers every
field from the Offer, Bruno's criteria and the current adapted CV (the adaptation stored under
the adapt stage's cache key, the one the package page shows), in that adaptation's
``target_language``.

Each answer passes :func:`propulse.domain.tone.check_text` and
:func:`propulse.domain.language.detect` (a determined language other than the target is a
mismatch); its budget is checked in code points. An attempt that omits a field, or whose
answers break a tone rule or are in another language, is retried with a feedback turn naming
each field and its violation, up to :data:`MAX_ATTEMPTS` attempts in all; a budget overrun
never triggers a retry. After the last attempt, of the attempts that answered every field, the
one with the fewest flags, then the fewest answers over budget (the earliest on a tie), is
stored, every answer kept with its flags (also when a later attempt's call failed); when none
answered every field, the stage is ``failed`` and nothing is stored.

Each run is addressed by its run key (AD-8): a draft already stored under the same key is
returned without a model call, and a zero-cost cache hit is recorded, unless the caller forces
a new run. The configuration version folds in the prompt, the ``ANSWER_DRAFTER`` chain and the
tone and language gates' versions. A cost-cap refusal is ``degraded``, a model or store failure
``failed``; nothing is stored then. No claim gate runs on answers: prose has no one-to-one
source, and the prompt forbids inventing.

``on_progress`` receives ``Attempt n of 3`` when an attempt starts and ``Attempt n of 3: <gate>
check failed`` per gate it failed (``fields``, ``tone`` or ``language``): codes only. Entries
carry run keys, hashes, counts, field indexes and rule codes; an answer, the CV and the Offer's
text never reach an entry or stdout.
"""

import json
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from propulse import observability
from propulse.domain.adaptation import Adaptation
from propulse.domain.answers import (
    AnswerDraft,
    AnswerField,
    AnswerInputs,
    AnswerLanguage,
    AnswerProfile,
    DraftedAnswer,
    DraftOutput,
    NewAnswerDraft,
    is_over_budget,
    open_questions,
    run_key,
)
from propulse.domain.ats import anticipate
from propulse.domain.components import Component
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.language import LANGUAGE_VERSION, detect
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.run_keys import KEY_SEPARATOR, forced_run_key
from propulse.domain.tone import TONE_VERSION, ToneRule, check_text
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt import attempt_line
from propulse.pipeline.stages.adapt_reasons import MAX_ATTEMPTS
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.answers import AnswerDraftRepository
from propulse.ports.cost import CostLedger
from propulse.ports.errors import (
    AdaptationError,
    CostCapExceeded,
    LlmError,
    NoCvImported,
    StoreError,
)
from propulse.ports.llm import LLMGateway
from propulse.ports.scoring import CriteriaRepository

PROMPT_PATH: Final = Path(__file__).resolve().parents[1] / "prompts" / "answers.md"
ROLE: Final = LlmRole.ANSWER_DRAFTER
DRAFTED_EVENT: Final = "offer.answers_drafted"
FAILED_EVENT: Final = "offer.answers_failed"
CHECK_FAILED_EVENT: Final = "offer.answers_check_failed"
ATTEMPT_FAILED_EVENT: Final = "offer.answers_attempt_failed"
STATUS_CACHE_HIT: Final = "cache_hit"
STATUS_NO_QUESTION: Final = "no_open_question"
FIELDS_GATE: Final = "fields"
TONE_GATE: Final = "tone"
LANGUAGE_GATE: Final = "language"
NOT_ADAPTED: Final = "the CV is not adapted to this Offer yet: adapt it first"
STORE_FAILED: Final = "the answer drafts could not be read or written: check the app's output"
FIELDS_MISSING: Final = (
    f"the drafter left open questions unanswered after {MAX_ATTEMPTS} attempts: "
    "run the generation again"
)
_MS_PER_S: Final = 1000
OFFER_TAG: Final = "offer"
LANGUAGE_TAG: Final = "target_language"
FIELDS_TAG: Final = "fields"
CV_TAG: Final = "cv"
PROFILE_TAG: Final = "profile"
REJECTED_TAG: Final = "rejected"
FEEDBACK_INTRO: Final = (
    "Your answers failed a check. The `<rejected>` block lists, as JSON, the fields you left "
    "unanswered (`missing_fields`) and, per field (`answers`), each tone rule its text broke "
    "(`tone`), the language it was detected in when that is not the target (`language`) and "
    "its length when over its budget (`over_budget`). Answer every field again, following "
    "every rule: answer each missing field, fix each tone violation, write every answer in the "
    "target language and keep each within its budget."
)
_ESCAPED_LT: Final = "\\u003c"

type Drafted = StageResult[AnswerDraft]
type Progress = Callable[[str], None]
type CacheKey = Callable[[Offer], str]
type Indexes = tuple[int, ...]


def _json_block(value: object) -> str:
    """``value`` as JSON whose ``<`` are escaped, so it cannot forge a delimiter."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", _ESCAPED_LT)


def _blocks(*blocks: tuple[str, str]) -> str:
    return "\n".join(f"<{tag}>\n{body}\n</{tag}>" for tag, body in blocks)


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read the drafter's versioned prompt file."""
    return path.read_text(encoding="utf-8")


def _new_nonce() -> str:
    return str(uuid7())


def _no_progress(line: str) -> None:
    return None


def gate_answer(field: AnswerField, text: str, target: AnswerLanguage) -> DraftedAnswer:
    """``text`` as the answer to ``field``, with its budget, tone and language flags."""
    detected = detect((text,))
    return DraftedAnswer(
        field=field.label,
        text=text,
        char_budget=field.char_budget,
        over_budget=is_over_budget(text, field.char_budget),
        tone_violations=check_text(text).violations,
        language_mismatch=detected if detected is not None and detected != target else None,
    )


@dataclass(frozen=True)
class AnswerAttempt:
    """One drafter call's gated answers.

    Attributes:
        output: The model's answer, as it wrote it.
        answers: The gated answers of the fields it answered, in the fields' order.
        missing: The labels of the fields it left unanswered, in the fields' order.
        indexes: Each field's index in the field list, by label.
    """

    output: DraftOutput
    answers: tuple[DraftedAnswer, ...]
    missing: tuple[str, ...]
    indexes: dict[str, int]

    @property
    def complete(self) -> bool:
        """Whether every field got an answer."""
        return not self.missing

    @property
    def passed(self) -> bool:
        """Whether every field got an answer that passed tone and language."""
        return self.complete and not any(answer.flagged for answer in self.answers)

    @property
    def flag_count(self) -> int:
        """How many tone and language flags its answers carry."""
        return sum(answer.flag_count for answer in self.answers)

    @property
    def rank(self) -> tuple[int, int]:
        """Its flags, then its answers over budget: the lower, the better kept."""
        return self.flag_count, sum(answer.over_budget for answer in self.answers)

    def missing_indexes(self) -> Indexes:
        """The field indexes of the fields left unanswered."""
        return tuple(self.indexes[label] for label in self.missing)

    def failed_gates(self) -> tuple[str, ...]:
        """The codes of the gates the attempt failed, in a fixed order."""
        failed = (
            (FIELDS_GATE, bool(self.missing)),
            (TONE_GATE, any(answer.tone_violations for answer in self.answers)),
            (LANGUAGE_GATE, any(answer.language_mismatch for answer in self.answers)),
        )
        return tuple(gate for gate, hit in failed if hit)

    def rule_counts(self) -> dict[str, int]:
        """How many tone violations per rule code over every answer; never a phrase."""
        counts = Counter(
            violation.rule.value for answer in self.answers for violation in answer.tone_violations
        )
        return {rule.value: counts.get(rule.value, 0) for rule in ToneRule}


def gate_attempt(
    output: DraftOutput, fields: tuple[AnswerField, ...], target: AnswerLanguage
) -> AnswerAttempt:
    """Match the model's answers to ``fields`` by label, then gate each.

    Labels are compared stripped on both sides; the first non-blank text of a label wins. A
    field without one is missing.
    """
    texts: dict[str, str] = {}
    for answer in output.answers:
        text = answer.text.strip()
        if text:
            texts.setdefault(answer.field.strip(), text)
    answers = tuple(
        gate_answer(field, texts[field.label.strip()], target)
        for field in fields
        if field.label.strip() in texts
    )
    missing = tuple(field.label for field in fields if field.label.strip() not in texts)
    indexes = {field.label: index for index, field in enumerate(fields)}
    return AnswerAttempt(output=output, answers=answers, missing=missing, indexes=indexes)


def answers_hash(answers: tuple[DraftedAnswer, ...]) -> str:
    """The short hash of the answers' JSON: what entries carry instead of the answers."""
    return short_hash("[" + ",".join(answer.model_dump_json() for answer in answers) + "]")


def _flag_payload(
    answers: tuple[DraftedAnswer, ...], indexes: dict[str, int]
) -> dict[str, Indexes]:
    """The field indexes of the answers over budget, tone-flagged and language-flagged."""

    def where(hit: Callable[[DraftedAnswer], bool]) -> Indexes:
        return tuple(indexes[answer.field] for answer in answers if hit(answer))

    return {
        "over_budget": where(lambda answer: answer.over_budget),
        "tone_flagged": where(lambda answer: bool(answer.tone_violations)),
        "language_flagged": where(lambda answer: answer.language_mismatch is not None),
    }


class AnswersStage:
    """Drafts the answers to one Offer's open questions at a time; see the module docstring."""

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        drafts: AnswerDraftRepository,
        adaptations: AdaptationRepository,
        criteria: CriteriaRepository,
        ledger: CostLedger,
        adapt_cache_key: CacheKey,
        call_budget_s: float,
        chain_version: str,
        prompt: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        nonce: Callable[[], str] = _new_nonce,
    ) -> None:
        """Wire the stage.

        Args:
            gateway: The one door to the models.
            drafts: The append-only answer drafts.
            adaptations: The adaptations, for the current adapted CV.
            criteria: Bruno's criteria, for the ``<profile>`` block.
            ledger: The cost ledger, for cache hits.
            adapt_cache_key: The adapt stage's ``cache_key(offer)``: the key of the Offer's
                current adaptation; raises the adapt stage's precondition errors.
            call_budget_s: The budget of one ANSWER_DRAFTER call, in seconds.
            chain_version: The short hash of the ANSWER_DRAFTER chain's rows.
            prompt: The drafter's system prompt; ``pipeline/prompts/answers.md`` by default.
            clock: A monotonic clock in seconds, for the duration.
            nonce: A fresh string per forced run, so a forced run key is new.
        """
        self._gateway = gateway
        self._drafts = drafts
        self._adaptations = adaptations
        self._criteria = criteria
        self._ledger = ledger
        self._adapt_cache_key = adapt_cache_key
        self._budget = call_budget_s
        self._prompt = load_prompt() if prompt is None else prompt
        self._config = short_hash(
            KEY_SEPARATOR.join(
                (short_hash(self._prompt), chain_version, TONE_VERSION, LANGUAGE_VERSION)
            )
        )
        self._clock = clock
        self._nonce = nonce

    @property
    def prompt_version(self) -> str:
        """The short hash of the drafter's prompt text."""
        return short_hash(self._prompt)

    @property
    def config_version(self) -> str:
        """The short hash of the prompt, the chain and the tone and language gates."""
        return self._config

    def run(
        self, offer: Offer, *, force: bool = False, on_progress: Progress | None = None
    ) -> Drafted:
        """Draft the answers to ``offer``'s open questions.

        Args:
            offer: The Offer, its CV already adapted.
            force: Call the model even when these inputs were already drafted.
            on_progress: Receives one line per attempt started and per gate an attempt
                failed; attempt numbers and gate codes only.

        Returns:
            ``ok`` with the stored draft (none without an open question); ``degraded`` when
            the cost cap refused the call; ``failed`` when the CV is not adapted, a model or
            the store failed, or no attempt answered every field; nothing is stored then.
        """
        started = self._clock()
        progress = _no_progress if on_progress is None else on_progress
        fields = open_questions(anticipate(offer.apply_url or offer.listing_url))
        if not fields:
            return self._no_question(offer, started)
        try:
            adaptation = self._adaptations.latest_cached(self._adapt_cache_key(offer))
            profile = self._profile()
        except (AdaptationError, NoCvImported) as err:
            return self._failed(offer, None, None, started, "failed", str(err), err)
        except StoreError as err:
            return self._failed(offer, None, None, started, "failed", STORE_FAILED, err)
        if adaptation is None:
            return self._failed(offer, None, None, started, "failed", NOT_ADAPTED, None)
        inputs = self._inputs(offer, fields, adaptation, profile)
        return self._run(offer, inputs, force=force, progress=progress, started=started)

    def _profile(self) -> AnswerProfile:
        current = self._criteria.current()
        if current is None:
            return AnswerProfile()
        criteria = current.criteria
        return AnswerProfile(
            locations=tuple(criteria.locations),
            work_arrangements=tuple(criteria.work_arrangements),
            seniority=criteria.seniority,
            sectors=tuple(criteria.sectors_preferred),
        )

    @staticmethod
    def _inputs(
        offer: Offer,
        fields: tuple[AnswerField, ...],
        adaptation: Adaptation,
        profile: AnswerProfile,
    ) -> AnswerInputs:
        return AnswerInputs(
            offer_id=offer.id,
            title=offer.title,
            company=offer.company,
            description=offer.description or "",
            target_language=adaptation.target_language,
            fields=fields,
            cv_document=adaptation.cv_document,
            profile=profile,
        )

    def _run(
        self, offer: Offer, inputs: AnswerInputs, *, force: bool, progress: Progress, started: float
    ) -> Drafted:
        digest = inputs.input_hash()
        key = run_key(offer.id, digest, self._config)
        reported = key  # the forced run's own key, once derived
        try:
            cached = self._drafts.latest_cached(key)
            if cached is not None and not force:
                return self._cache_hit(cached, key, digest, started)
            this_run = key if cached is None else forced_run_key(key, self._nonce())
            reported = this_run
            best = self._attempts(offer, inputs, this_run, digest, progress)
            if best is None:
                return self._failed(
                    offer, this_run, digest, started, "failed", FIELDS_MISSING, None
                )
            stored = self._drafts.add(
                NewAnswerDraft(
                    run_key=this_run,
                    cache_key=key,
                    offer_id=offer.id,
                    target_language=inputs.target_language,
                    prompt_version=self.prompt_version,
                    answers=best.answers,
                )
            )
        except CostCapExceeded as err:
            return self._failed(offer, reported, digest, started, "degraded", str(err), err)
        except LlmError as err:
            return self._failed(offer, reported, digest, started, "failed", str(err), err)
        except StoreError as err:
            return self._failed(offer, reported, digest, started, "failed", STORE_FAILED, err)
        self._emit_drafted(stored, key, digest, started, inputs.fields, cache_hit=False)
        return StageResult(
            status="ok",
            run_key=stored.run_key,
            duration_ms=self._elapsed_ms(started),
            artifact=stored,
        )

    def _cache_hit(self, cached: AnswerDraft, key: str, digest: str, started: float) -> Drafted:
        self._ledger.record_cache_hit(ROLE.value, key, cached.run_key)
        fields = tuple(
            AnswerField(label=answer.field, char_budget=answer.char_budget)
            for answer in cached.answers
        )
        self._emit_drafted(cached, key, digest, started, fields, cache_hit=True)
        return StageResult(
            status="ok",
            run_key=key,
            duration_ms=self._elapsed_ms(started),
            artifact=cached,
            cache_hit=True,
        )

    def _attempts(
        self, offer: Offer, inputs: AnswerInputs, this_run: str, digest: str, progress: Progress
    ) -> AnswerAttempt | None:
        """Draft and gate up to :data:`MAX_ATTEMPTS` times.

        Returns:
            The first attempt that answered every field cleanly; else, among those that
            answered every field, the one with the fewest flags (the earliest on a tie), also
            when a later attempt's call failed; else ``None``.

        Raises:
            CostCapExceeded: The cost cap refused a call before any attempt answered every field.
            LlmError: A model call failed before any attempt answered every field.
        """
        messages = self._messages(inputs)
        usable: AnswerAttempt | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            progress(attempt_line(attempt))
            try:
                output = self._gateway.complete(
                    ROLE, messages, DraftOutput, self._budget, run_key=this_run
                )
            except (CostCapExceeded, LlmError) as err:
                if usable is None:
                    raise
                self._emit_attempt_failed(offer, this_run, digest, attempt, err)
                return usable
            gated = gate_attempt(output, inputs.fields, inputs.target_language)
            if gated.passed:
                return gated
            if gated.complete and (usable is None or gated.rank < usable.rank):
                usable = gated
            self._emit_check_failed(offer, gated, this_run, digest, attempt)
            for gate in gated.failed_gates():
                progress(f"{attempt_line(attempt)}: {gate} check failed")
            if attempt < MAX_ATTEMPTS:
                messages = [*messages, *self._feedback(gated, inputs.target_language)]
        return usable

    def _messages(self, inputs: AnswerInputs) -> list[ChatMessage]:
        """The system prompt, then one user turn of five delimited blocks.

        The Offer, the fields, the CV and the profile are JSON; every ``<`` inside them is
        written as its JSON unicode escape, so a text can never close its block or open another.
        """
        offer = {
            "title": inputs.title,
            "company": inputs.company,
            "description": inputs.description,
        }
        fields = [
            {"field": field.label, "char_budget": field.char_budget} for field in inputs.fields
        ]
        content = _blocks(
            (OFFER_TAG, _json_block(offer)),
            (LANGUAGE_TAG, inputs.target_language),
            (FIELDS_TAG, _json_block(fields)),
            (CV_TAG, _json_block(inputs.cv_document.model_dump(mode="json"))),
            (PROFILE_TAG, _json_block(inputs.profile.model_dump(mode="json"))),
        )
        return [
            ChatMessage(role="system", content=self._prompt),
            ChatMessage(role="user", content=content),
        ]

    @staticmethod
    def _feedback(gated: AnswerAttempt, target: AnswerLanguage) -> list[ChatMessage]:
        """The drafter's rejected answer, then a user turn naming each field and its violation."""
        answers = [
            {
                "field": answer.field,
                "tone": [
                    {"rule": item.rule.value, "phrase": item.phrase, "detail": item.detail}
                    for item in answer.tone_violations
                ],
                "language": (
                    None
                    if answer.language_mismatch is None
                    else {"detected": answer.language_mismatch, "target": target}
                ),
                "over_budget": (
                    {"length": len(answer.text), "budget": answer.char_budget}
                    if answer.over_budget
                    else None
                ),
            }
            for answer in gated.answers
            if answer.flagged or answer.over_budget
        ]
        rejected = {"missing_fields": list(gated.missing), "answers": answers}
        return [
            ChatMessage(role="assistant", content=gated.output.model_dump_json()),
            ChatMessage(
                role="user",
                content=f"{FEEDBACK_INTRO}\n{_blocks((REJECTED_TAG, _json_block(rejected)))}",
            ),
        ]

    def _no_question(self, offer: Offer, started: float) -> Drafted:
        observability.emit(
            DRAFTED_EVENT,
            component=Component.ANSWER_DRAFTER,
            offer_id=offer.id,
            status=STATUS_NO_QUESTION,
            duration_ms=self._elapsed_ms(started),
            payload={"answers": 0},
        )
        return StageResult(status="ok", duration_ms=self._elapsed_ms(started))

    def _emit_drafted(
        self,
        draft: AnswerDraft,
        key: str,
        digest: str,
        started: float,
        fields: tuple[AnswerField, ...],
        *,
        cache_hit: bool,
    ) -> None:
        indexes = {field.label: index for index, field in enumerate(fields)}
        observability.emit(
            DRAFTED_EVENT,
            component=Component.ANSWER_DRAFTER,
            offer_id=draft.offer_id,
            run_key=key,
            input_hash=digest,
            output_hash=answers_hash(draft.answers),
            status=STATUS_CACHE_HIT if cache_hit else "ok",
            duration_ms=self._elapsed_ms(started),
            payload={
                "target_language": draft.target_language,
                "prompt_version": draft.prompt_version,
                "stored_run_key": draft.run_key,
                "answers": len(draft.answers),
                **_flag_payload(draft.answers, indexes),
            },
        )

    def _emit_check_failed(
        self, offer: Offer, gated: AnswerAttempt, this_run: str, digest: str, attempt: int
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
                **_flag_payload(gated.answers, gated.indexes),
                **gated.rule_counts(),
            },
        )

    def _emit_attempt_failed(
        self, offer: Offer, this_run: str, digest: str, attempt: int, error: Exception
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

    def _failed(
        self,
        offer: Offer,
        key: str | None,
        digest: str | None,
        started: float,
        status: str,
        reason: str,
        error: Exception | None,
    ) -> Drafted:
        observability.emit(
            FAILED_EVENT,
            component=Component.ANSWER_DRAFTER,
            level="warning" if status == "degraded" else "error",
            offer_id=offer.id,
            run_key=key,
            input_hash=digest,
            status=status,
            duration_ms=self._elapsed_ms(started),
            payload={} if error is None else observability.describe_error(error),
        )
        return StageResult(
            status="degraded" if status == "degraded" else "failed",
            reason=reason,
            run_key=key,
            duration_ms=self._elapsed_ms(started),
        )

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))
