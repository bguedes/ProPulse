"""What an Ensemble evaluation depends on, hashed (story 4.7).

The CI gate (``scripts/eval_gate.py``) refuses results older than the newest change to an
Ensemble prompt, a ``models.toml`` row or the weighting. The harness records these hashes with
every run and the gate recomputes them; any difference makes the results stale.

- Each file under ``propulse/ensemble/prompts`` (the adapters', the shared fidelity rules and
  the Judge's), hashed as text with its line endings normalised, so a Windows checkout and CI
  agree.
- The baseline's prompts, ``pipeline/prompts/adapt.md`` and ``extract_claims.md`` (the
  claim extractor every candidate's gate calls), the same way.
- ``propulse/ensemble/prompt_files.py``, which holds the adapters' and the Judge's user-turn
  templates: hashed as a whole file (any edit there makes the results stale), since the config
  ring may not import the Ensemble.
- The ``models.toml`` rows, hashed as parsed (every field of every row), so a comment edit
  changes nothing while a model, a timeout or a retry count does.
- The weighting of the criteria (:func:`propulse.domain.evaluation.weighting_hash`).
"""

import json
from pathlib import Path
from typing import Final

from propulse.config.models import ModelConfig, load_model_config
from propulse.config.providers import load_endpoints
from propulse.domain.evaluation import WEIGHTING_KEY, weighting_hash
from propulse.domain.hashing import short_hash

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
PROMPTS_DIR: Final = REPO_ROOT / "propulse" / "ensemble" / "prompts"
MODELS_KEY: Final = "propulse/config/models.toml"
TRACKED_FILES: Final = (
    "propulse/pipeline/prompts/adapt.md",
    "propulse/pipeline/prompts/extract_claims.md",
    "propulse/ensemble/prompt_files.py",
)
"""The baseline's prompts and the Ensemble's templates, by repository path."""


def text_hash(path: Path) -> str:
    """The short hash of ``path``'s UTF-8 text, CRLF and CR read as LF."""
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
    return short_hash(text)


def routing_hash(config: ModelConfig) -> str:
    """The short hash of every row of ``config``, every field included."""
    rows = {name: row.model_dump(mode="json") for name, row in sorted(config.rows.items())}
    return short_hash(json.dumps(rows, sort_keys=True, separators=(",", ":")))


def tracked_hashes(
    *,
    prompts_dir: Path = PROMPTS_DIR,
    root: Path = REPO_ROOT,
    config: ModelConfig | None = None,
) -> dict[str, str]:
    """The hash of each tracked input of an evaluation, keyed by its repository path.

    Args:
        prompts_dir: The Ensemble's prompt files.
        root: The repository root :data:`TRACKED_FILES` are read under.
        config: The routing; the shipped ``models.toml`` (and ``providers.toml``) by default.

    Raises:
        ModelConfigError: The shipped routing is not valid.
        OSError: A tracked file could not be read.
    """
    routing = load_model_config(endpoints=load_endpoints()) if config is None else config
    hashes = {
        f"propulse/ensemble/prompts/{path.name}": text_hash(path)
        for path in sorted(prompts_dir.glob("*.md"))
    }
    hashes.update({name: text_hash(root / name) for name in TRACKED_FILES})
    hashes[MODELS_KEY] = routing_hash(routing)
    hashes[WEIGHTING_KEY] = weighting_hash()
    return hashes
