"""The answers stage (story 3.8): one draft per open question, gated on tone and language.

The fields are the ``open_question`` entries of the Offer's field list as the resolver answers
it (story 6.4: the observed list when a read of its form is stored, with the employer's real
labels and ``maxlength`` budgets, else the one anticipated from its apply URL, else its listing
URL); a ``fact`` or ``choice`` field is never drafted. An observed list changes the run key, so
a draft made before the read is stale; without one, the stage is ``ok`` at once, with no model call
and nothing stored. Otherwise one ``ANSWER_DRAFTER`` call, through the gateway, answers every
field from the Offer, Bruno's criteria and the current adapted CV (the adaptation stored under
the adapt stage's cache key, the one the package page shows), in that adaptation's
``target_language``.

Each answer passes :func:`propulse.domain.tone.check_text` and
:func:`propulse.domain.language.detect` (a determined language other than the target is a
mismatch); its budget is checked in code points. Then the claim check (retro 3, S1): one
``CLAIM_EXTRACTOR`` call per attempt reads every sentence of every answer
(:func:`propulse.domain.claim_diff.sentence_items`) as an experience claim or not, with the
canonical claims it restates, against the claim set of the CV version the adaptation was built
from; the pure :func:`propulse.domain.claim_diff.diff_answers` reports each experience claim
without a valid source as an invented claim, and the answer's ``claim_check`` is ``flagged``
(else ``passed``). An attempt that omits a field, or whose answers break a tone rule, are in
another language or invent a claim, is retried with a feedback turn naming each field and its
violation, up to :data:`MAX_ATTEMPTS` attempts in all (so at most six calls); a budget overrun
never triggers a retry. After the last attempt, of the attempts that answered every field, the
one with the fewest flags (invented claims included), then the fewest invented claims, then
the fewest answers over budget (the earliest on a tie), is stored, every answer kept with its
flags (also when a later attempt's call failed); when none answered every field, the stage is
``failed`` and nothing is stored. When the extractor call fails after the drafter's succeeded,
the loop stops: the earlier complete, checked attempt is stored when there is one, else that
attempt's answers unchecked (``claim_check: None``, never passed); a cost-cap refusal of
the extractor makes the stage ``degraded``, its answers stored, and a model failure leaves it
``ok``. The check never blocks Copy Package.

Each run is addressed by its run key (AD-8): a draft already stored under the same key is
returned without a model call, and a zero-cost cache hit is recorded, unless the caller forces
a new run or an answer of that draft was not claim-checked (it is run again). The configuration
version folds in both prompts, the ``ANSWER_DRAFTER`` and ``CLAIM_EXTRACTOR`` chains, the answer
comparator's version and the tone and language gates' versions.
A cost-cap refusal of the drafter is ``degraded``, a model or store failure ``failed``; nothing
is stored then.

``on_progress`` receives ``Attempt n of 3`` when an attempt starts, ``Attempt n of 3: <gate>
check failed`` per gate it failed (``fields``, ``tone``, ``language`` or ``claims``) and
``Attempt n of 3: claims check skipped`` when the extractor call failed: codes only. Entries
carry run keys, hashes, counts, field indexes and rule and reason codes; an answer, a claim, the
CV and the Offer's text never reach an entry or stdout.
"""

import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

from propulse import observability
from propulse.domain.adaptation import Adaptation
from propulse.domain.answer_plan import plan_answers
from propulse.domain.answers import (
    ANSWERS_SCOPE,
    AnswerDraft,
    AnswerField,
    AnswerInputs,
    AnswerProfile,
    DraftedAnswer,
    DraftOutput,
    NewAnswerDraft,
    open_questions,
    run_key,
    scoped_run_key,
)
from propulse.domain.ats import AtsTarget
from propulse.domain.claim_diff import (
    ANSWER_COMPARATOR_VERSION,
    SentenceExtraction,
    SentenceItem,
    cv_name_text,
    entry_digit_runs,
    sentence_items,
)
from propulse.domain.claims import ClaimSet, position_employers
from propulse.domain.components import Component
from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.language import LANGUAGE_VERSION
from propulse.domain.llm import ChatMessage, LlmRole
from propulse.domain.offers import Offer
from propulse.domain.run_keys import KEY_SEPARATOR, forced_run_key
from propulse.domain.tone import TONE_VERSION
from propulse.pipeline.field_lists import ANTICIPATED, FieldLists
from propulse.pipeline.results import StageResult
from propulse.pipeline.stages.adapt import attempt_line
from propulse.pipeline.stages.adapt_reasons import MAX_ATTEMPTS
from propulse.pipeline.stages.answers_events import (
    ATTEMPT_FAILED_EVENT as ATTEMPT_FAILED_EVENT,
)
from propulse.pipeline.stages.answers_events import (
    CHECK_FAILED_EVENT as CHECK_FAILED_EVENT,
)
from propulse.pipeline.stages.answers_events import (
    CLAIM_CHECK_SKIPPED_EVENT as CLAIM_CHECK_SKIPPED_EVENT,
)
from propulse.pipeline.stages.answers_events import (
    emit_attempt_failed,
    emit_check_failed,
    emit_claim_check_skipped,
)
from propulse.pipeline.stages.answers_gates import (
    CANONICAL_TAG,
    CLAIMS_GATE,
    SENTENCES_TAG,
    AnswerAttempt,
    Canonical,
    Kept,
    answers_hash,
    blocks,
    claim_checked,
    feedback,
    flag_payload,
    gate_attempt,
    is_checked,
    json_block,
    kept_block,
)
from propulse.ports.adaptation import AdaptationRepository
from propulse.ports.answers import AnswerDraftRepository
from propulse.ports.cost import CostLedger
from propulse.ports.errors import (
    AdaptationError,
    CostCapExceeded,
    LlmError,
    NoCvImported,
    NotAdapted,
    StoreError,
)
from propulse.ports.inputs import InputsRepository
from propulse.ports.llm import LLMGateway
from propulse.ports.scoring import CriteriaRepository

PROMPTS: Final = Path(__file__).resolve().parents[1] / "prompts"
PROMPT_PATH: Final = PROMPTS / "answers.md"
EXTRACT_PROMPT_PATH: Final = PROMPTS / "extract_answer_claims.md"
ROLE: Final = LlmRole.ANSWER_DRAFTER
EXTRACTOR_ROLE: Final = LlmRole.CLAIM_EXTRACTOR
DRAFTED_EVENT: Final = "offer.answers_drafted"
FAILED_EVENT: Final = "offer.answers_failed"
STATUS_CACHE_HIT: Final = "cache_hit"
STATUS_NO_QUESTION: Final = "no_open_question"
NOT_ADAPTED: Final = "the CV is not adapted to this Offer yet: adapt it first"
CV_VERSION_MISSING: Final = (
    "the CV version this adaptation was built from is missing: adapt the CV again"
)
STORE_FAILED: Final = "the answer drafts could not be read or written: check the app's output"
LIST_UNREAD: Final = (
    "the form's stored field list could not be read: read the form again, then regenerate "
    "the answers"
)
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

type Drafted = StageResult[AnswerDraft]
type Progress = Callable[[str], None]
type CacheKey = Callable[[Offer], str]


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read the drafter's versioned prompt file."""
    return path.read_text(encoding="utf-8")


def _new_nonce() -> str:
    return str(uuid7())


def _no_progress(line: str) -> None:
    return None


class AnswersStage:
    """Drafts the answers to one Offer's open questions at a time; see the module docstring."""

    def __init__(
        self,
        gateway: LLMGateway,
        *,
        drafts: AnswerDraftRepository,
        adaptations: AdaptationRepository,
        inputs: InputsRepository,
        criteria: CriteriaRepository,
        ledger: CostLedger,
        adapt_cache_key: CacheKey,
        call_budget_s: float,
        chain_version: str,
        extractor_budget_s: float,
        extractor_chain_version: str,
        prompt: str | None = None,
        extract_prompt: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        nonce: Callable[[], str] = _new_nonce,
        field_lists: FieldLists = ANTICIPATED,
    ) -> None:
        """Wire the stage.

        Args:
            gateway: The one door to the models.
            drafts: The append-only answer drafts.
            adaptations: The adaptations, for the current adapted CV.
            inputs: The CV versions, for the claim set of the version the adaptation was built
                from.
            criteria: Bruno's criteria, for the ``<profile>`` block.
            ledger: The cost ledger, for cache hits.
            adapt_cache_key: The adapt stage's ``cache_key(offer)``: the key of the Offer's
                current adaptation; raises the adapt stage's precondition errors.
            call_budget_s: The budget of one ANSWER_DRAFTER call, in seconds.
            chain_version: The short hash of the ANSWER_DRAFTER chain's rows.
            extractor_budget_s: The budget of one CLAIM_EXTRACTOR call, in seconds.
            extractor_chain_version: The short hash of the CLAIM_EXTRACTOR chain's rows.
            prompt: The drafter's system prompt; ``pipeline/prompts/answers.md`` by default.
            extract_prompt: The extractor's system prompt;
                ``pipeline/prompts/extract_answer_claims.md`` by default.
            clock: A monotonic clock in seconds, for the duration.
            nonce: A fresh string per forced run, so a forced run key is new.
            field_lists: The resolver of each Offer's field list (story 6.4); anticipated
                only by default.
        """
        self._gateway = gateway
        self._lists = field_lists
        self._drafts = drafts
        self._adaptations = adaptations
        self._inputs = inputs
        self._criteria = criteria
        self._ledger = ledger
        self._adapt_cache_key = adapt_cache_key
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
                    ANSWER_COMPARATOR_VERSION,
                    TONE_VERSION,
                    LANGUAGE_VERSION,
                )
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
        """The short hash of both prompts, both chains, the comparator and the two gates."""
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
            the cost cap refused the drafter, nothing stored, or the extractor, the answers
            stored unchecked; ``failed`` when the CV is not adapted, a model or the store
            failed, or no attempt answered every field; nothing is stored then.
        """
        started = self._clock()
        progress = _no_progress if on_progress is None else on_progress
        prepared = self._prepare(offer, self._lists.current(offer), started)
        if isinstance(prepared, StageResult):
            return prepared
        inputs, canonical = prepared
        return self._run(offer, inputs, canonical, force=force, progress=progress, started=started)

    def run_answers(
        self, offer: Offer, *, force: bool = False, on_progress: Progress | None = None
    ) -> Drafted:
        """Redo only the answers (story 9.2): draft the new or changed questions, keep the rest.

        Against the stored adaptation, never a CV model call. The plan
        (:func:`~propulse.domain.answer_plan.plan_answers`) keeps each checked draft of the
        same cleaned label, budget and language, when the current draft was made in the current
        context (its cache key, recomputed for its own questions, is its stored one); the rest
        is drafted in one call per attempt, the kept answers given as read-only context, then
        gated and claim-checked as :meth:`run` does. The row stored holds every answer, under
        the full inputs' cache key, a run key naming the scope, the questions drafted and the
        draft it builds on, and the labels it drafted. With nothing to draft, the current draft
        is a cache hit under that key, else re-stored under it without a call. On a fallback
        list (the stored one unreadable) it is ``degraded``, nothing stored. Bruno's edits are
        never read or written.

        Args:
            offer: The Offer, its CV already adapted.
            force: Unused: an answers-only run is never forced.
            on_progress: As :meth:`run`.

        Returns:
            As :meth:`run`.
        """
        del force  # a kept draft is kept; only the questions without one are drafted
        started = self._clock()
        progress = _no_progress if on_progress is None else on_progress
        resolved = self._lists.resolve(offer)
        if resolved.target.fallback:  # never draft against a list standing in for the read one
            return self._failed(offer, None, None, started, "degraded", LIST_UNREAD, None)
        prepared = self._prepare(offer, resolved.target, started)
        if isinstance(prepared, StageResult):
            return prepared
        inputs, canonical = prepared
        return self._run_subset(
            offer, inputs, canonical, resolved.aliases, progress=progress, started=started
        )

    def _prepare(
        self, offer: Offer, target: AtsTarget, started: float
    ) -> tuple[AnswerInputs, Canonical] | Drafted:
        """The inputs of a run on ``target``'s open questions and its claim set, else its end.

        Returns:
            The inputs and the canonical claims; else ``ok`` without an open question, or
            ``failed`` when the CV is not adapted, its version is missing or the store failed.
        """
        fields = open_questions(target)
        if not fields:
            return self._no_question(offer, started)
        try:
            adaptation = self._adaptations.latest_cached(self._adapt_cache_key(offer))
            profile = self._profile()
            version = None if adaptation is None else self._inputs.get(adaptation.cv_version)
        except (AdaptationError, NoCvImported) as err:
            return self._failed(offer, None, None, started, "failed", str(err), err)
        except StoreError as err:
            return self._failed(offer, None, None, started, "failed", STORE_FAILED, err)
        if adaptation is None:
            return self._failed(offer, None, None, started, "failed", NOT_ADAPTED, None)
        if version is None:
            return self._failed(offer, None, None, started, "failed", CV_VERSION_MISSING, None)
        canonical = Canonical(
            claims=version.claim_set,
            employers=position_employers(version.cv_document),
            entry_digits=entry_digit_runs(version.cv_document),
            cv_text=cv_name_text(version.cv_document),
        )
        return self._answer_inputs(offer, fields, adaptation, profile), canonical

    def cache_key(self, offer: Offer, target: AtsTarget | None = None) -> str:
        """The cache key a fresh run of the Offer's answers would get now.

        It hashes the current adaptation's CV and language, the open questions, the Offer's
        text, Bruno's criteria and the stage's configuration, as :meth:`run` does; Copy Package
        compares a stored draft's ``cache_key`` with it (Epic 3 retro, S2), passing the field
        list it resolved for the same request (``target``; resolved here otherwise).

        Raises:
            NotAdapted: No passed adaptation is stored under the current adapt key.
            AdaptationError: The adapt stage's key could not be computed.
            NoCvImported: No CV is imported.
            StoreError: The store could not be read.
        """
        listed = self._lists.current(offer) if target is None else target
        fields = open_questions(listed)
        adaptation = self._adaptations.latest_cached(self._adapt_cache_key(offer))
        if adaptation is None:
            raise NotAdapted(offer.display_no)
        inputs = self._answer_inputs(offer, fields, adaptation, self._profile())
        return run_key(offer.id, inputs.input_hash(), self._config)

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
    def _answer_inputs(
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
        self,
        offer: Offer,
        inputs: AnswerInputs,
        canonical: Canonical,
        *,
        force: bool,
        progress: Progress,
        started: float,
    ) -> Drafted:
        digest = inputs.input_hash()
        key = run_key(offer.id, digest, self._config)
        reported = key  # the forced run's own key, once derived
        try:
            cached = self._drafts.latest_cached(key)
            if cached is not None and not force and is_checked(cached):
                return self._cache_hit(cached, key, digest, started)
            this_run = key if cached is None else forced_run_key(key, self._nonce())
            reported = this_run
            kept = self._attempts(offer, inputs, canonical, this_run, digest, progress)
            best = kept.attempt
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
            status="ok" if kept.refused is None else "degraded",
            reason=None if kept.refused is None else str(kept.refused),
            run_key=stored.run_key,
            duration_ms=self._elapsed_ms(started),
            artifact=stored,
            cost_capped=kept.refused is not None,
        )

    def _run_subset(
        self,
        offer: Offer,
        inputs: AnswerInputs,
        canonical: Canonical,
        aliases: Mapping[str, str],
        *,
        progress: Progress,
        started: float,
    ) -> Drafted:
        """The answers-only run of :meth:`run_answers` on prepared inputs."""
        digest = inputs.input_hash()
        key = run_key(offer.id, digest, self._config)
        reported = key
        try:
            previous = self._drafts.current(offer.id)
            plan = plan_answers(
                inputs.fields,
                previous,
                target_language=inputs.target_language,
                aliases=aliases,
                reusable=self._made_here(offer, inputs, previous),
            )
            if previous is not None and previous.cache_key == key and not plan.to_draft:
                return self._cache_hit(previous, key, digest, started)
            subset = inputs.model_copy(update={"fields": plan.to_draft})
            base = None if previous is None else previous.run_key
            reported = scoped_run_key(key, ANSWERS_SCOPE, subset.input_hash(), base)
            context = tuple(plan.kept.values())
            kept = (
                self._attempts(offer, subset, canonical, reported, digest, progress, context)
                if plan.to_draft
                else Kept(None)
            )
            if plan.to_draft and kept.attempt is None:
                return self._failed(
                    offer, reported, digest, started, "failed", FIELDS_MISSING, None
                )
            stored = self._drafts.add(
                NewAnswerDraft(
                    run_key=reported,
                    cache_key=key,
                    offer_id=offer.id,
                    target_language=inputs.target_language,
                    prompt_version=self.prompt_version,
                    answers=plan.merged(() if kept.attempt is None else kept.attempt.answers),
                    drafted=plan.drafted_labels,
                )
            )
        except CostCapExceeded as err:
            return self._failed(offer, reported, digest, started, "degraded", str(err), err)
        except LlmError as err:
            return self._failed(offer, reported, digest, started, "failed", str(err), err)
        except StoreError as err:
            return self._failed(offer, reported, digest, started, "failed", STORE_FAILED, err)
        scope: dict[str, str | int] = {
            "scope": ANSWERS_SCOPE,
            "kept": len(plan.kept),
            "drafted": len(plan.to_draft),
            "changed": len(plan.changed),
        }
        self._emit_drafted(stored, key, digest, started, inputs.fields, cache_hit=False, **scope)
        return StageResult(
            status="ok" if kept.refused is None else "degraded",
            reason=None if kept.refused is None else str(kept.refused),
            run_key=stored.run_key,
            duration_ms=self._elapsed_ms(started),
            artifact=stored,
            cost_capped=kept.refused is not None,
        )

    def _made_here(self, offer: Offer, inputs: AnswerInputs, previous: AnswerDraft | None) -> bool:
        """Whether ``previous`` was drafted in ``inputs``' context, for its own questions.

        Its cache key is recomputed from ``inputs`` with its own questions and language: equal,
        it was made for the same adaptation, Offer text, criteria and configuration.
        """
        if previous is None:
            return False
        own = tuple(
            AnswerField(label=answer.field, char_budget=answer.char_budget)
            for answer in previous.answers
        )
        then = inputs.model_copy(
            update={"fields": own, "target_language": previous.target_language}
        )
        return run_key(offer.id, then.input_hash(), self._config) == previous.cache_key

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
        self,
        offer: Offer,
        inputs: AnswerInputs,
        canonical: Canonical,
        this_run: str,
        digest: str,
        progress: Progress,
        context: tuple[DraftedAnswer, ...] = (),
    ) -> Kept:
        """Draft, gate and check the claims up to :data:`MAX_ATTEMPTS` times.

        ``context`` holds the answers an answers-only run keeps, shown to the drafter read-only.

        Returns:
            The first attempt that answered every field cleanly; else, among those that
            answered every field, the one with the lowest :attr:`AnswerAttempt.rank` (the
            earliest on a tie), also when a later drafter call failed; when an extractor call
            failed, the one kept so far (checked), else that attempt unchecked if it answered
            every field, with the refusal when the cost cap refused it; else no attempt.

        Raises:
            CostCapExceeded: The cost cap refused a call before any attempt answered every field.
            LlmError: A model call failed before any attempt answered every field.
        """
        messages = self._messages(inputs, context)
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
                emit_attempt_failed(offer, this_run, digest, attempt, err)
                return Kept(usable)
            gated = gate_attempt(output, inputs.fields, inputs.target_language)
            try:
                gated = self._check_claims(gated, canonical, this_run)
            except (CostCapExceeded, LlmError) as err:
                emit_claim_check_skipped(offer, gated, this_run, digest, attempt, err)
                progress(f"{attempt_line(attempt)}: {CLAIMS_GATE} check skipped")
                kept = usable if usable is not None or not gated.complete else gated
                if kept is None:
                    raise
                return Kept(kept, err if isinstance(err, CostCapExceeded) else None)
            if gated.passed:
                return Kept(gated)
            if gated.complete and (usable is None or gated.rank < usable.rank):
                usable = gated
            emit_check_failed(offer, gated, this_run, digest, attempt)
            for gate in gated.failed_gates():
                progress(f"{attempt_line(attempt)}: {gate} check failed")
            if attempt < MAX_ATTEMPTS:
                messages = [*messages, *feedback(gated, inputs.target_language)]
        return Kept(usable)

    def _check_claims(
        self, gated: AnswerAttempt, canonical: Canonical, this_run: str
    ) -> AnswerAttempt:
        """One extractor call over every sentence of ``gated``, then the pure comparator.

        Without a sentence, every answer passes without a call.

        Raises:
            CostCapExceeded: The cost cap refused the call.
            LlmError: The call failed.
        """
        items = sentence_items((answer.field, answer.text) for answer in gated.answers)
        extraction = (
            SentenceExtraction()
            if not items
            else self._gateway.complete(
                EXTRACTOR_ROLE,
                self._extract_messages(canonical.claims, items),
                SentenceExtraction,
                self._extractor_budget,
                run_key=this_run,
            )
        )
        return claim_checked(gated, canonical, items, extraction)

    def _extract_messages(
        self, canonical: ClaimSet, items: tuple[SentenceItem, ...]
    ) -> list[ChatMessage]:
        """The extractor's system prompt, then the canonical claims and the numbered sentences.

        Both are JSON whose ``<`` are escaped, so a sentence can never close its block.
        """
        claims = [
            {"fingerprint": claim.fingerprint, "kind": claim.kind.value, "text": claim.text}
            for claim in canonical.claims
        ]
        content = blocks(
            (CANONICAL_TAG, json_block(claims)),
            (SENTENCES_TAG, json_block([item.model_dump(mode="json") for item in items])),
        )
        return [
            ChatMessage(role="system", content=self._extract_prompt),
            ChatMessage(role="user", content=content),
        ]

    def _messages(
        self, inputs: AnswerInputs, context: tuple[DraftedAnswer, ...] = ()
    ) -> list[ChatMessage]:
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
        content = blocks(
            (OFFER_TAG, json_block(offer)),
            (LANGUAGE_TAG, inputs.target_language),
            (FIELDS_TAG, json_block(fields)),
            (CV_TAG, json_block(inputs.cv_document.model_dump(mode="json"))),
            (PROFILE_TAG, json_block(inputs.profile.model_dump(mode="json"))),
        ) + kept_block(context)
        return [
            ChatMessage(role="system", content=self._prompt),
            ChatMessage(role="user", content=content),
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
        **scope: str | int,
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
                **flag_payload(draft.answers, indexes),
                **scope,
            },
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
            cost_capped=isinstance(error, CostCapExceeded),
        )

    def _elapsed_ms(self, started: float) -> int:
        return max(0, round((self._clock() - started) * _MS_PER_S))
