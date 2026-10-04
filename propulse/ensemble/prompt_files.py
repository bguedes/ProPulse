"""The Ensemble's versioned prompt files and the configuration version they feed (AD-8).

One file per adapter under ``propulse/ensemble/prompts`` says what it optimises; one shared
file, ``fidelity.md``, holds the fidelity rules derived from the baseline adaptation prompt
(``pipeline/prompts/adapt.md``: never invent, keep the canonical claims). Each adapter's system
prompt is its own file followed by those rules (:func:`compose`). The user turn is one fixed
template of four delimited blocks, :data:`USER_TEMPLATE`. The Judge (story 4.3) has its own
prompt, ``judge.md``, without the fidelity rules, and its own user turn,
:data:`JUDGE_TEMPLATE`, whose last block holds the survivors. Every composed prompt's hash (so
the fidelity rules' too), the Judge's, both templates' and each role's chain version (the
three adapters' and ``JUDGE``'s) fold into :func:`config_version`, so editing any of them
changes every node's run key.

Reading the files needs no LangChain import: the templates are composed in
:mod:`propulse.ensemble.prompting`, only when the Ensemble runs.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from propulse.domain.ensemble import (
    MAX_RATIONALE_LENGTH,
    MAX_VERDICT_LENGTH,
    SCORE_MAX,
    SCORE_MIN,
    EnsembleAdapter,
)
from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole
from propulse.domain.run_keys import KEY_SEPARATOR

PROMPTS_DIR: Final = Path(__file__).resolve().parent / "prompts"
FIDELITY_PATH: Final = PROMPTS_DIR / "fidelity.md"
JUDGE_PATH: Final = PROMPTS_DIR / "judge.md"
JUDGE_LIMITS: Final = {
    "SCORE_MIN": SCORE_MIN,
    "SCORE_MAX": SCORE_MAX,
    "MAX_VERDICT_LENGTH": MAX_VERDICT_LENGTH,
    "MAX_RATIONALE_LENGTH": MAX_RATIONALE_LENGTH,
}
"""The schema limits ``judge.md`` states, each written ``{{NAME}}`` there: the same constants
the Judge's answer is validated against, so the prompt and the schema never disagree."""
_COMMENT_START: Final = "<!--"
OFFER_VARIABLE: Final = "offer"
LANGUAGE_VARIABLE: Final = "target_language"
KEYWORDS_VARIABLE: Final = "keywords"
CV_VARIABLE: Final = "cv"
USER_TEMPLATE: Final = (
    "<offer>\n{offer}\n</offer>\n"
    "<target_language>\n{target_language}\n</target_language>\n"
    "<keywords>\n{keywords}\n</keywords>\n"
    "<cv>\n{cv}\n</cv>"
)
"""The user turn: the baseline adaptation's four blocks, each body filled in as given."""
CANDIDATES_VARIABLE: Final = "candidates"
JUDGE_TEMPLATE: Final = (
    "<offer>\n{offer}\n</offer>\n"
    "<target_language>\n{target_language}\n</target_language>\n"
    "<keywords>\n{keywords}\n</keywords>\n"
    "<candidates>\n{candidates}\n</candidates>"
)
"""The Judge's user turn: the Offer, the language, the keywords, then the survivors."""


def prompt_path(adapter: EnsembleAdapter) -> Path:
    """The adapter's prompt file: ``prompts/<adapter>.md``."""
    return PROMPTS_DIR / f"{adapter.value}.md"


def _without_comment(text: str) -> str:
    """``text`` without its leading comment line, if it has one."""
    first, _, rest = text.partition("\n")
    return rest if first.startswith(_COMMENT_START) else text


def load_fidelity() -> str:
    """The shared fidelity rules, without the file's leading comment line."""
    return _without_comment(FIDELITY_PATH.read_text(encoding="utf-8"))


def fill_limits(text: str) -> str:
    """``text`` with each ``{{NAME}}`` of :data:`JUDGE_LIMITS` replaced by its value.

    Raises:
        ValueError: A ``{{`` placeholder is left that names no limit.
    """
    for name, value in JUDGE_LIMITS.items():
        text = text.replace(f"{{{{{name}}}}}", str(value))
    if "{{" in text:
        raise ValueError("the Judge's prompt names a limit that does not exist")
    return text


def load_judge_prompt() -> str:
    """The Judge's system prompt, without the leading comment, its schema limits filled in."""
    return fill_limits(_without_comment(JUDGE_PATH.read_text(encoding="utf-8")))


def compose(adapter_prompt: str, fidelity: str) -> str:
    """An adapter's system prompt: what it optimises, then the shared fidelity rules."""
    return f"{adapter_prompt.rstrip()}\n\n{fidelity}"


def load_prompts() -> dict[EnsembleAdapter, str]:
    """Every adapter's composed system prompt, in adapter order."""
    fidelity = load_fidelity()
    return {
        adapter: compose(prompt_path(adapter).read_text(encoding="utf-8"), fidelity)
        for adapter in EnsembleAdapter
    }


def config_version(
    prompts: Mapping[EnsembleAdapter, str],
    chain_versions: Mapping[LlmRole, str],
    judge_prompt: str,
) -> str:
    """The Ensemble's configuration version: every prompt, both templates and every chain.

    Args:
        prompts: Each adapter's system prompt.
        chain_versions: The short hash of each adapter role's chain rows, and of ``JUDGE``'s.
        judge_prompt: The Judge's system prompt.

    Returns:
        The short hash of the adapters' prompt hashes and chain versions, in adapter order,
        then the user template's hash, then the Judge's prompt hash, chain version and
        template hash.

    Raises:
        KeyError: An adapter has no prompt, or a role no chain version.
    """
    parts = [
        part
        for adapter in EnsembleAdapter
        for part in (short_hash(prompts[adapter]), chain_versions[adapter.role])
    ]
    judge = (short_hash(judge_prompt), chain_versions[LlmRole.JUDGE], short_hash(JUDGE_TEMPLATE))
    return short_hash(KEY_SEPARATOR.join((*parts, short_hash(USER_TEMPLATE), *judge)))
