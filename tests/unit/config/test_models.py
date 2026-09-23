"""``models.toml``: the shipped defaults, and every strict-load failure naming the role or key."""

import re
from pathlib import Path

import pytest

from propulse.config.models import (
    DEFAULT_MODELS_PATH,
    ModelConfigError,
    load_model_config,
)
from propulse.domain.llm import LlmRole, Provider

SHIPPED = DEFAULT_MODELS_PATH.read_text(encoding="utf-8")


def _row(name: str, **overrides: object) -> str:
    keys: dict[str, object] = {
        "provider": "ollama",
        "model": "qwen3:14b",
        "effort": "medium",
        "timeout_s": 60,
        "max_retries": 1,
        "temperature": 0.0,
        "seed": 42,
    }
    keys.update(overrides)
    lines = [f"[roles.{name}]"]
    for key, value in keys.items():
        if value is None:
            continue
        rendered = f'"{value}"' if isinstance(value, str) else repr(value).lower()
        lines.append(f"{key} = {rendered}")
    return "\n".join(lines) + "\n"


def _document(**rows: str) -> str:
    base = {role.value: _row(role.value) for role in LlmRole}
    base.update(rows)
    return "\n".join(text for text in base.values() if text)


def _load(tmp_path: Path, text: str) -> None:
    path = tmp_path / "models.toml"
    path.write_text(text, encoding="utf-8")
    load_model_config(path)


def _fails(tmp_path: Path, text: str, *names: str) -> str:
    with pytest.raises(ModelConfigError) as caught:
        _load(tmp_path, text)
    message = str(caught.value)
    assert "\n" not in message
    assert message.startswith("models.toml: ")
    for name in names:
        assert name in message
    return message


def test_the_shipped_file_maps_every_role_to_qwen_on_lm_studio() -> None:
    config = load_model_config()

    for role in LlmRole:
        row = config.for_role(role)
        assert row.provider is Provider.LMSTUDIO
        assert row.model == "qwen/qwen3-14b"
        assert row.temperature is not None
        assert row.seed is not None
    assert config.local_providers() == (Provider.LMSTUDIO,)


def test_the_shipped_judge_falls_back_to_the_cloud_row() -> None:
    config = load_model_config()

    judge, cloud = config.chain(LlmRole.JUDGE)

    assert judge.fallback == "JUDGE_CLOUD"
    assert cloud.name == "JUDGE_CLOUD"
    assert cloud.provider is Provider.ANTHROPIC
    assert cloud.model == "claude-opus-5"
    assert cloud.effort == "medium"
    assert cloud.temperature is None
    assert cloud.seed is None
    assert [row.name for row in config.chain(LlmRole.SCORER)] == ["SCORER"]


def test_the_shipped_file_documents_the_sampling_rule_and_the_local_model() -> None:
    assert "reject sampling" in SHIPPED
    assert "the identifier LM Studio shows for a model you have loaded" in SHIPPED
    assert "ollama list" in SHIPPED


def test_the_shipped_local_rows_carry_no_effort() -> None:
    config = load_model_config()

    assert all(config.for_role(role).effort is None for role in LlmRole)


def test_the_rows_are_read_only() -> None:
    config = load_model_config()

    with pytest.raises(TypeError):
        config.rows["SCORER"] = config.rows["JUDGE"]  # type: ignore[index]


def test_a_missing_role_row_names_the_role(tmp_path: Path) -> None:
    _fails(tmp_path, _document(CV_ADAPTER=""), "CV_ADAPTER")


def test_an_unknown_key_names_the_role_and_the_key(tmp_path: Path) -> None:
    text = _document(SCORER=_row("SCORER", top_p=0.9))

    _fails(tmp_path, text, "SCORER", "top_p")


def test_an_unknown_top_level_key_is_named(tmp_path: Path) -> None:
    _fails(tmp_path, "budget = 10\n" + _document(), "budget")


def test_no_roles_table_fails(tmp_path: Path) -> None:
    _fails(tmp_path, "", "[roles]")


def test_a_row_that_is_not_a_table_fails(tmp_path: Path) -> None:
    text = _document(SCORER="") + '\n[roles]\nSCORER = "qwen"\n'

    _fails(tmp_path, text, "SCORER")


@pytest.mark.parametrize("key", ["temperature", "seed"])
def test_sampling_on_an_anthropic_row_names_the_role_and_key(tmp_path: Path, key: str) -> None:
    overrides: dict[str, object] = {"provider": "anthropic", "model": "claude-opus-5"}
    overrides.update({"temperature": None, "seed": None, key: 1})
    text = _document(SCORER=_row("SCORER", **overrides))

    message = _fails(tmp_path, text, "SCORER", key)
    assert "anthropic" in message


@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
@pytest.mark.parametrize("key", ["temperature", "seed"])
def test_a_local_row_must_pin_sampling(tmp_path: Path, key: str, provider: str) -> None:
    text = _document(SCORER=_row("SCORER", provider=provider, **{key: None}))

    message = _fails(tmp_path, text, "SCORER", key)
    assert f"on an {provider} row" in message


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("provider", "openai"),
        ("effort", "max"),
        ("timeout_s", 0),
        ("max_retries", -1),
        ("max_retries", 1.5),
        ("model", ""),
    ],
)
def test_an_invalid_value_names_the_role_and_key(tmp_path: Path, key: str, value: object) -> None:
    text = _document(SCORER=_row("SCORER", **{key: value}))

    _fails(tmp_path, text, "SCORER", key)


def test_a_missing_required_key_is_named(tmp_path: Path) -> None:
    text = _document(SCORER=_row("SCORER", model=None))

    message = _fails(tmp_path, text, "SCORER", "model")
    assert "required" in message


@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
def test_effort_is_optional_on_a_local_row(tmp_path: Path, provider: str) -> None:
    _load(tmp_path, _document(SCORER=_row("SCORER", provider=provider, effort=None)))


def test_an_lmstudio_row_loads_with_pinned_sampling_and_no_effort(tmp_path: Path) -> None:
    path = tmp_path / "models.toml"
    row = _row("SCORER", provider="lmstudio", model="qwen/qwen3-14b", effort=None)
    path.write_text(_document(SCORER=row), encoding="utf-8")

    scorer = load_model_config(path).for_role(LlmRole.SCORER)

    assert scorer.provider is Provider.LMSTUDIO
    assert (scorer.temperature, scorer.seed, scorer.effort) == (0.0, 42, None)


def test_the_local_providers_are_listed_once_in_enum_order(tmp_path: Path) -> None:
    path = tmp_path / "models.toml"
    providers = ["lmstudio", "ollama", "lmstudio"]  # lmstudio listed first, and repeated
    rows = {
        role.value: _row(role.value, provider=providers[index % len(providers)])
        for index, role in enumerate(LlmRole)
    }
    path.write_text(_document(**rows), encoding="utf-8")

    assert load_model_config(path).local_providers() == (Provider.OLLAMA, Provider.LMSTUDIO)


def test_effort_is_required_on_an_anthropic_row(tmp_path: Path) -> None:
    cloud = _row(
        "SCORER",
        provider="anthropic",
        model="claude-opus-5",
        effort=None,
        temperature=None,
        seed=None,
    )

    message = _fails(tmp_path, _document(SCORER=cloud), "SCORER", "effort")
    assert "required" in message


@pytest.mark.parametrize("key", ["timeout_s", "temperature"])
@pytest.mark.parametrize("value", ["inf", "nan"])
def test_non_finite_numbers_are_refused(tmp_path: Path, key: str, value: str) -> None:
    text = _document(SCORER=_row("SCORER", **{key: None}) + f"{key} = {value}\n")

    _fails(tmp_path, text, "SCORER", key)


def test_a_non_utf8_file_fails_as_a_config_error(tmp_path: Path) -> None:
    path = tmp_path / "models.toml"
    path.write_bytes(_document().encode("utf-8") + b"\n# caf\xe9\n")

    with pytest.raises(ModelConfigError, match="UTF-8"):
        load_model_config(path)


def test_an_orphan_row_is_refused(tmp_path: Path) -> None:
    text = _document(EXTRA=_row("EXTRA"))

    _fails(tmp_path, text, "EXTRA")


def test_a_fallback_to_a_missing_row_is_named(tmp_path: Path) -> None:
    text = _document(JUDGE=_row("JUDGE", fallback="NOWHERE"))

    _fails(tmp_path, text, "JUDGE", "fallback", "NOWHERE")


def test_a_fallback_cycle_is_named(tmp_path: Path) -> None:
    text = _document(
        SCORER=_row("SCORER", fallback="JUDGE"), JUDGE=_row("JUDGE", fallback="SCORER")
    )

    message = _fails(tmp_path, text, "cycle")
    assert re.search(r"(SCORER -> JUDGE -> SCORER|JUDGE -> SCORER -> JUDGE)", message)


def test_a_self_fallback_is_a_cycle(tmp_path: Path) -> None:
    _fails(tmp_path, _document(SCORER=_row("SCORER", fallback="SCORER")), "SCORER -> SCORER")


def test_a_fallback_only_row_is_accepted(tmp_path: Path) -> None:
    cloud = _row(
        "CLOUD",
        provider="anthropic",
        model="claude-opus-5",
        temperature=None,
        seed=None,
    )
    text = _document(JUDGE=_row("JUDGE", fallback="CLOUD"), CLOUD=cloud)

    _load(tmp_path, text)


def test_invalid_toml_fails(tmp_path: Path) -> None:
    _fails(tmp_path, "[roles.SCORER\n", "TOML")


def test_a_missing_file_fails(tmp_path: Path) -> None:
    with pytest.raises(ModelConfigError, match="could not be read"):
        load_model_config(tmp_path / "models.toml")


@pytest.mark.parametrize("value", [0, -5, 1.5, '"many"'])
def test_an_invalid_output_budget_is_named(tmp_path: Path, value: object) -> None:
    text = _document(SCORER=_row("SCORER") + f"max_output_tokens = {value}\n")

    _fails(tmp_path, text, "SCORER", "max_output_tokens")


def test_the_output_budget_defaults_and_can_be_set(tmp_path: Path) -> None:
    text = _document(SCORER=_row("SCORER") + "max_output_tokens = 4096\n")
    path = tmp_path / "models.toml"
    path.write_text(text, encoding="utf-8")

    config = load_model_config(path)

    assert config.rows["SCORER"].max_output_tokens == 4096
    assert config.rows["JUDGE"].max_output_tokens == 16000
