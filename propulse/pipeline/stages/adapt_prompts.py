"""The adaptation stage's prompts and the messages built from them (stories 3.1, 3.4-3.6).

The adapter sees its system prompt, then one user turn of four delimited blocks; a retry adds
the rejected answer and a user turn naming what each gate rejected. The extractor sees its own
system prompt, then the canonical claims and the numbered items of one candidate. Every block
body is JSON whose ``<`` are escaped, so a text can never close its block or open another.
"""

import json
from pathlib import Path
from typing import Final

from propulse.domain.adaptation import AdaptInputs, GatedAttempt
from propulse.domain.claim_diff import numbered_items
from propulse.domain.claims import ClaimSet
from propulse.domain.cv import CvDocument
from propulse.domain.keywords import prepare
from propulse.domain.llm import ChatMessage
from propulse.domain.offers import TargetLanguage

PROMPTS: Final = Path(__file__).resolve().parents[1] / "prompts"
PROMPT_PATH: Final = PROMPTS / "adapt.md"
EXTRACT_PROMPT_PATH: Final = PROMPTS / "extract_claims.md"
OFFER_TAG: Final = "offer"
LANGUAGE_TAG: Final = "target_language"
KEYWORDS_TAG: Final = "keywords"
CV_TAG: Final = "cv"
ITEMS_TAG: Final = "items"
CANONICAL_TAG: Final = "canonical"
REJECTED_TAG: Final = "rejected"
FEEDBACK_INTRO: Final = (
    "Your adapted CV failed the claim check, the language check, the tone check or the keyword "
    "check. The `<rejected>` block lists, as JSON, each item that restates no fact of the CV "
    "(`fabrications`, with the reason), each fact you must keep but dropped (`dropped`), each "
    "tone rule the text broke (`tone`, with the rule, the phrase or bullet, and what is wrong), "
    "each keyword missing from the summary and the first experience entry (`missing_keywords`) "
    "and, when the text is not in the target language, the language it was detected in "
    "(`language`, with `detected` and `target`). Answer with the whole adapted CV again, "
    "following every rule: remove or correct each fabricated item, keep each dropped fact, state "
    "numbers exactly as the CV does, fix each tone violation, surface each missing keyword in "
    "the summary or the first experience entry, and write every text field in the target "
    "language."
)
_ESCAPED_LT: Final = "\\u003c"


def _json_block(value: object) -> str:
    """``value`` as JSON whose ``<`` are escaped, so it cannot forge a delimiter."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True).replace("<", _ESCAPED_LT)


def _blocks(*blocks: tuple[str, str]) -> str:
    return "\n".join(f"<{tag}>\n{body}\n</{tag}>" for tag, body in blocks)


def load_prompt(path: Path = PROMPT_PATH) -> str:
    """Read a versioned prompt file; the adapter's by default."""
    return path.read_text(encoding="utf-8")


def adapt_messages(prompt: str, inputs: AdaptInputs) -> list[ChatMessage]:
    """The system prompt, then one user turn of four delimited blocks.

    The Offer, the keywords and the CV are JSON inside ``<offer>``, ``<keywords>`` and
    ``<cv>``; every ``<`` inside them is written as its JSON unicode escape, so a text can
    never close its block or open another. The CV is the canonical one prepared by
    :func:`~propulse.domain.keywords.prepare`: the lines carrying a keyword come first.

    Args:
        prompt: The adapter's system prompt.
        inputs: The run's inputs.

    Returns:
        The adapter's first two messages.
    """
    prepared = prepare(inputs.cv_document, inputs.keywords)
    offer = {
        "title": inputs.title,
        "company": inputs.company,
        "description": inputs.description,
    }
    content = _blocks(
        (OFFER_TAG, _json_block(offer)),
        (LANGUAGE_TAG, inputs.target_language),
        (KEYWORDS_TAG, _json_block(list(inputs.keywords))),
        (CV_TAG, _json_block(prepared.model_dump(mode="json"))),
    )
    return [
        ChatMessage(role="system", content=prompt),
        ChatMessage(role="user", content=content),
    ]


def feedback_messages(gated: GatedAttempt, target: TargetLanguage) -> list[ChatMessage]:
    """The adapter's rejected answer, then a user turn naming each rejected item and rule.

    Args:
        gated: The attempt that failed a gate.
        target: The Offer's target language.

    Returns:
        The two messages a retry appends.
    """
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
        "missing_keywords": list(gated.missing),
        "language": (
            None if gated.detected is None else {"detected": gated.detected, "target": target}
        ),
    }
    return [
        ChatMessage(role="assistant", content=gated.output.model_dump_json()),
        ChatMessage(
            role="user",
            content=f"{FEEDBACK_INTRO}\n{_blocks((REJECTED_TAG, _json_block(rejected)))}",
        ),
    ]


def extract_messages(prompt: str, canonical: ClaimSet, output: CvDocument) -> list[ChatMessage]:
    """The extractor's system prompt, then the canonical claims and the numbered items.

    Args:
        prompt: The extractor's system prompt.
        canonical: The canonical claims of the source CV.
        output: The candidate CV whose items are paired.

    Returns:
        The extractor's two messages.
    """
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
        ChatMessage(role="system", content=prompt),
        ChatMessage(role="user", content=content),
    ]
