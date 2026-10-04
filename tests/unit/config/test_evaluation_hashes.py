"""The hashes an Ensemble evaluation records (story 4.7): prompts, routing rows, weighting."""

from pathlib import Path

from propulse.config.evaluation import (
    MODELS_KEY,
    PROMPTS_DIR,
    TRACKED_FILES,
    routing_hash,
    text_hash,
    tracked_hashes,
)
from propulse.config.models import ModelConfig, load_model_config
from propulse.domain.evaluation import WEIGHTING_KEY, weighting_hash


def test_every_ensemble_prompt_the_routing_and_the_weighting_are_tracked() -> None:
    hashes = tracked_hashes()

    prompts = {f"propulse/ensemble/prompts/{path.name}" for path in PROMPTS_DIR.glob("*.md")}
    assert "propulse/ensemble/prompts/judge.md" in prompts
    assert set(hashes) == {*prompts, *TRACKED_FILES, MODELS_KEY, WEIGHTING_KEY}
    assert "propulse/pipeline/prompts/adapt.md" in hashes
    assert "propulse/pipeline/prompts/extract_claims.md" in hashes
    assert "propulse/ensemble/prompt_files.py" in hashes
    assert hashes[WEIGHTING_KEY] == weighting_hash()
    assert hashes == tracked_hashes()


def test_line_endings_never_change_a_prompts_hash(tmp_path: Path) -> None:
    lf, crlf = tmp_path / "lf.md", tmp_path / "crlf.md"
    lf.write_bytes(b"one\ntwo\n")
    crlf.write_bytes(b"one\r\ntwo\r\n")

    assert text_hash(lf) == text_hash(crlf)


def test_a_prompt_edit_changes_its_hash_only(tmp_path: Path) -> None:
    (tmp_path / "ats.md").write_text("ATS first", encoding="utf-8")
    (tmp_path / "judge.md").write_text("Judge", encoding="utf-8")
    before = tracked_hashes(prompts_dir=tmp_path)

    (tmp_path / "judge.md").write_text("Judge, edited", encoding="utf-8")
    after = tracked_hashes(prompts_dir=tmp_path)

    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"propulse/ensemble/prompts/judge.md"}


def test_a_routing_row_change_changes_the_routing_hash() -> None:
    config = load_model_config()
    judge = config.rows["JUDGE"]
    rows = {**config.rows, "JUDGE": judge.model_copy(update={"model": "other"})}
    edited = ModelConfig(rows=rows, endpoints=config.endpoints)

    assert routing_hash(config) == routing_hash(load_model_config())
    assert routing_hash(edited) != routing_hash(config)


def test_an_edit_to_the_baseline_prompt_or_the_templates_changes_their_hash(
    tmp_path: Path,
) -> None:
    for name in TRACKED_FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("v1", encoding="utf-8")
    before = tracked_hashes(root=tmp_path)

    (tmp_path / "propulse/pipeline/prompts/adapt.md").write_text("v2", encoding="utf-8")

    after = tracked_hashes(root=tmp_path)
    assert {name for name in before if before[name] != after[name]} == {
        "propulse/pipeline/prompts/adapt.md"
    }
