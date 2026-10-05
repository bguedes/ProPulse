"""The answers stage's gates and attempt records (story 3.8), split out of the stage.

:func:`gate_answer` flags one answer (budget, tone, language); :func:`gate_attempt` matches one
drafter output to its fields and gates each; :class:`AnswerAttempt` is one call's gated answers,
:class:`Kept` what the attempt loop keeps, and :class:`Canonical` the CV version the answers are
claim-checked against (:func:`claim_checked`). Pure: no model call, no store, no entry.
"""

import json
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Final

from propulse.domain.answers import (
    AnswerDraft,
    AnswerField,
    AnswerLanguage,
    ClaimCheck,
    DraftedAnswer,
    DraftOutput,
    is_over_budget,
)
from propulse.domain.claim_diff import (
    FABRICATION_REASONS,
    InventedClaim,
    SentenceExtraction,
    SentenceItem,
    diff_answers,
)
from propulse.domain.claims import ClaimSet
from propulse.domain.hashing import short_hash
from propulse.domain.language import detect
from propulse.domain.llm import ChatMessage
from propulse.domain.tone import ToneRule, check_text
from propulse.ports.errors import CostCapExceeded

FIELDS_GATE: Final = "fields"
TONE_GATE: Final = "tone"
LANGUAGE_GATE: Final = "language"
CLAIMS_GATE: Final = "claims"

type Indexes = tuple[int, ...]

REJECTED_TAG: Final = "rejected"
CANONICAL_TAG: Final = "canonical"
SENTENCES_TAG: Final = "sentences"
FEEDBACK_INTRO: Final = (
    "Your answers failed a check. The `<rejected>` block lists, as JSON, the fields you left "
    "unanswered (`missing_fields`), per field (`answers`) each tone rule its text broke "
    "(`tone`), the language it was detected in when that is not the target (`language`) and "
    "its length when over its budget (`over_budget`), and each sentence that claims experience "
    "the CV does not hold (`claims`, with its field, its text and the reason). Answer every "
    "field again, following every rule: answer each missing field, fix each tone violation, "
    "write every answer in the target language, keep each within its budget, and remove each "
    "claimed experience or restate only what the CV says, numbers exactly as it writes them."
)
_ESCAPED_LT: Final = "\\u003c"


def json_block(value: object) -> str:
    """``value`` as JSON whose ``<`` are escaped, so it cannot forge a delimiter."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", _ESCAPED_LT)


def blocks(*blocks: tuple[str, str]) -> str:
    """Each ``(tag, body)`` as ``<tag>`` lines around its body, one after the other."""
    return "\n".join(f"<{tag}>\n{body}\n</{tag}>" for tag, body in blocks)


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
        """Whether every field got an answer that passed tone, language and claims."""
        return self.complete and not any(answer.flagged for answer in self.answers)

    @property
    def flag_count(self) -> int:
        """How many tone, language and invented-claim flags its answers carry."""
        return sum(answer.flag_count for answer in self.answers)

    @property
    def invented_count(self) -> int:
        """How many invented claims its answers carry."""
        return sum(len(answer.invented_claims) for answer in self.answers)

    @property
    def rank(self) -> tuple[int, int, int]:
        """Its flags, then its invented claims, then its answers over budget: lower is better."""
        return (
            self.flag_count,
            self.invented_count,
            sum(answer.over_budget for answer in self.answers),
        )

    def missing_indexes(self) -> Indexes:
        """The field indexes of the fields left unanswered."""
        return tuple(self.indexes[label] for label in self.missing)

    def failed_gates(self) -> tuple[str, ...]:
        """The codes of the gates the attempt failed, in a fixed order."""
        failed = (
            (FIELDS_GATE, bool(self.missing)),
            (TONE_GATE, any(answer.tone_violations for answer in self.answers)),
            (LANGUAGE_GATE, any(answer.language_mismatch for answer in self.answers)),
            (CLAIMS_GATE, any(answer.claim_check == "flagged" for answer in self.answers)),
        )
        return tuple(gate for gate, hit in failed if hit)

    def rule_counts(self) -> dict[str, int]:
        """How many tone violations per rule code over every answer; never a phrase."""
        counts = Counter(
            violation.rule.value for answer in self.answers for violation in answer.tone_violations
        )
        return {rule.value: counts.get(rule.value, 0) for rule in ToneRule}

    def reason_counts(self) -> dict[str, int]:
        """How many invented claims per reason code over every answer; never a claim."""
        counts = Counter(
            claim.reason for answer in self.answers for claim in answer.invented_claims
        )
        return {reason: counts.get(reason, 0) for reason in FABRICATION_REASONS}


@dataclass(frozen=True)
class Kept:
    """What the attempt loop keeps.

    Attributes:
        attempt: The attempt to store; ``None`` when none answered every field.
        refused: The cost-cap refusal of an extractor call that cut the loop short, which makes
            the stage ``degraded``; ``None`` otherwise.
    """

    attempt: AnswerAttempt | None
    refused: CostCapExceeded | None = None


@dataclass(frozen=True)
class Canonical:
    """What the answers are checked against: the CV version the adaptation was built from.

    Attributes:
        claims: Its claim set.
        employers: Each position claim's employer, normalised, by fingerprint.
        entry_digits: The digit runs of each claim's CV entry, by fingerprint.
        cv_text: The CV's text in name form, for the names an answer states.
    """

    claims: ClaimSet
    employers: Mapping[str, str]
    entry_digits: Mapping[str, frozenset[str]]
    cv_text: str


def claim_checked(
    gated: AnswerAttempt,
    canonical: Canonical,
    items: tuple[SentenceItem, ...],
    extraction: SentenceExtraction,
) -> AnswerAttempt:
    """``gated`` with each answer's invented claims and claim check, from ``extraction``."""
    verdict = diff_answers(
        canonical.claims,
        items,
        extraction,
        employers=canonical.employers,
        entry_digits=canonical.entry_digits,
        cv_text=canonical.cv_text,
    )
    answers = tuple(
        _with_claims(answer, verdict.for_field(answer.field)) for answer in gated.answers
    )
    return replace(gated, answers=answers)


def _with_claims(answer: DraftedAnswer, claims: tuple[InventedClaim, ...]) -> DraftedAnswer:
    check: ClaimCheck = "flagged" if claims else "passed"
    return answer.model_copy(update={"invented_claims": claims, "claim_check": check})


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


def is_checked(draft: AnswerDraft) -> bool:
    """Whether the claim check read every answer of ``draft``; an unchecked one is run again."""
    return all(answer.claim_check is not None for answer in draft.answers)


def answers_hash(answers: tuple[DraftedAnswer, ...]) -> str:
    """The short hash of the answers' JSON: what entries carry instead of the answers."""
    return short_hash("[" + ",".join(answer.model_dump_json() for answer in answers) + "]")


def flag_payload(answers: tuple[DraftedAnswer, ...], indexes: dict[str, int]) -> dict[str, Indexes]:
    """The field indexes of the answers over budget, tone-flagged and language-flagged."""

    def where(hit: Callable[[DraftedAnswer], bool]) -> Indexes:
        return tuple(indexes[answer.field] for answer in answers if hit(answer))

    return {
        "over_budget": where(lambda answer: answer.over_budget),
        "tone_flagged": where(lambda answer: bool(answer.tone_violations)),
        "language_flagged": where(lambda answer: answer.language_mismatch is not None),
        "claim_flagged": where(lambda answer: answer.claim_check == "flagged"),
        "claim_unchecked": where(lambda answer: answer.claim_check is None),
    }


def feedback(gated: AnswerAttempt, target: AnswerLanguage) -> list[ChatMessage]:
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
        if answer.tone_violations or answer.language_mismatch or answer.over_budget
    ]
    claims = [
        {"field": answer.field, "text": claim.text, "reason": claim.reason}
        for answer in gated.answers
        for claim in answer.invented_claims
    ]
    rejected = {"missing_fields": list(gated.missing), "answers": answers, "claims": claims}
    return [
        ChatMessage(role="assistant", content=gated.output.model_dump_json()),
        ChatMessage(
            role="user",
            content=f"{FEEDBACK_INTRO}\n{blocks((REJECTED_TAG, json_block(rejected)))}",
        ),
    ]


KEPT_TAG: Final = "kept_answers"
KEPT_INTRO: Final = (
    "The `<kept_answers>` block lists, as JSON, the answers already written for the form's "
    "other questions. They stay as they are: do not answer them again; read them only so your "
    "answers agree with them and do not repeat them."
)


def kept_block(context: tuple[DraftedAnswer, ...]) -> str:
    """The kept answers as a read-only block after the others, or ``""`` without one (9.2)."""
    if not context:
        return ""
    kept = [{"field": answer.field, "text": answer.text} for answer in context]
    return f"\n{KEPT_INTRO}\n{blocks((KEPT_TAG, json_block(kept)))}"
