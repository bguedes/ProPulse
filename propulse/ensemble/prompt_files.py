"""The Ensemble's versioned prompt files and the configuration version they feed (AD-8).

One file per adapter under ``propulse/ensemble/prompts`` says what it optimises; one shared
file, ``fidelity.md``, holds the fidelity rules derived from the baseline adaptation prompt
(``pipeline/prompts/adapt.md``: never invent, keep the canonical claims). Each adapter's system
prompt is its own file followed by those rules (:func:`compose`). The user turn is one fixed
template of four delimited blocks, :data:`USER_TEMPLATE`. Every composed prompt's hash (so the
fidelity rules' too), the template's and each adapter role's chain version fold into
:func:`config_version`, so editing any of them changes every node's run key.

Reading the files needs no LangChain import: the templates are composed in
:mod:`propulse.ensemble.prompting`, only when the Ensemble runs.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Final

from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole
from propulse.domain.run_keys import KEY_SEPARATOR

PROMPTS_DIR: Final = Path(__file__).resolve().parent / "prompts"
FIDELITY_PATH: Final = PROMPTS_DIR / "fidelity.md"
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


def prompt_path(adapter: EnsembleAdapter) -> Path:
    """The adapter's prompt file: ``prompts/<adapter>.md``."""
    return PROMPTS_DIR / f"{adapter.value}.md"


def load_fidelity() -> str:
    """The shared fidelity rules, without the file's leading comment line."""
    text = FIDELITY_PATH.read_text(encoding="utf-8")
    first, _, rest = text.partition("\n")
    return rest if first.startswith(_COMMENT_START) else text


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
    prompts: Mapping[EnsembleAdapter, str], chain_versions: Mapping[LlmRole, str]
) -> str:
    """The Ensemble's configuration version: every prompt, the user template and every chain.

    Args:
        prompts: Each adapter's system prompt.
        chain_versions: The short hash of each adapter role's chain rows.

    Returns:
        The short hash of the adapters' prompt hashes and chain versions, in adapter order,
        then the user template's hash.

    Raises:
        KeyError: An adapter has no prompt, or its role no chain version.
    """
    parts = [
        part
        for adapter in EnsembleAdapter
        for part in (short_hash(prompts[adapter]), chain_versions[adapter.role])
    ]
    return short_hash(KEY_SEPARATOR.join((*parts, short_hash(USER_TEMPLATE))))
