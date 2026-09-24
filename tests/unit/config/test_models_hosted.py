"""``models.toml`` rows on hosted endpoints: the endpoint key and the effort per reasoning style."""

from pathlib import Path
from types import MappingProxyType

import pytest

from propulse.config.models import ModelConfig, ModelConfigError, load_model_config
from propulse.config.providers import Endpoint, EndpointConfig
from propulse.domain.llm import LlmRole, Provider

STYLES = ("reasoning_effort", "enable_thinking", "thinking", "none")
EFFORTS = ("none", "low", "medium", "high")
ACCEPTED = {
    "reasoning_effort": {"none", "low", "medium", "high"},
    "enable_thinking": {"none", "high"},
    "thinking": {"none", "high"},
    "none": set(),
}


def endpoints(*styles: str) -> EndpointConfig:
    """One endpoint per style, named after it (``reasoning-effort`` and so on)."""
    table = {
        style.replace("_", "-"): Endpoint.model_validate(
            {
                "name": style.replace("_", "-"),
                "base_url": "https://api.example.test/v1",
                "structured_mode": "strict_schema",
                "reasoning_style": style,
                "data_policy": "test",
            }
        )
        for style in styles or STYLES
    }
    return EndpointConfig(endpoints=MappingProxyType(table))


def _local(name: str) -> str:
    return (
        f'[roles.{name}]\nprovider = "lmstudio"\nmodel = "m"\ntimeout_s = 60\nmax_retries = 1\n'
        "temperature = 0.0\nseed = 42\n"
    )


def _document(scorer: str) -> str:
    rows = {role.value: _local(role.value) for role in LlmRole}
    rows[LlmRole.SCORER.value] = scorer
    return "\n".join(rows.values())


def _hosted(**keys: object) -> str:
    base: dict[str, object] = {
        "provider": "openai_compatible",
        "endpoint": "reasoning-effort",
        "model": "gpt-x",
        "timeout_s": 60,
        "max_retries": 1,
    }
    base.update(keys)
    lines = ["[roles.SCORER]"]
    for key, value in base.items():
        if value is not None:
            lines.append(f'{key} = "{value}"' if isinstance(value, str) else f"{key} = {value}")
    return "\n".join(lines) + "\n"


def _load(tmp_path: Path, scorer: str, declared: EndpointConfig | None = None) -> ModelConfig:
    path = tmp_path / "models.toml"
    path.write_text(_document(scorer), encoding="utf-8")
    return load_model_config(path, declared or endpoints())


def _fails(tmp_path: Path, scorer: str, *names: str) -> str:
    with pytest.raises(ModelConfigError) as caught:
        _load(tmp_path, scorer)
    message = str(caught.value)
    assert message.startswith("models.toml: [roles.SCORER]")
    assert "\n" not in message
    for name in names:
        assert name in message
    return message


def test_an_openai_compatible_row_loads_with_its_declared_endpoint(tmp_path: Path) -> None:
    config = _load(tmp_path, _hosted(temperature=0.2, seed=7, max_output_tokens=2000))

    row = config.for_role(LlmRole.SCORER)
    assert row.provider is Provider.OPENAI_COMPATIBLE
    assert (row.endpoint, row.temperature, row.seed) == ("reasoning-effort", 0.2, 7)
    assert row.price_key == "reasoning-effort:gpt-x"
    assert "reasoning-effort" in config.endpoints
    assert config.hosted_rows() == (row,)


def test_sampling_is_optional_on_an_openai_compatible_row(tmp_path: Path) -> None:
    row = _load(tmp_path, _hosted()).for_role(LlmRole.SCORER)

    assert (row.temperature, row.seed, row.effort) == (None, None, None)


def test_an_openai_compatible_row_requires_an_endpoint(tmp_path: Path) -> None:
    _fails(tmp_path, _hosted(endpoint=None), "endpoint", "required")


def test_an_undeclared_endpoint_is_named(tmp_path: Path) -> None:
    _fails(tmp_path, _hosted(endpoint="nowhere"), "nowhere", "providers.toml")


@pytest.mark.parametrize(
    "row",
    [
        _local("SCORER") + 'endpoint = "reasoning-effort"\n',
        '[roles.SCORER]\nprovider = "anthropic"\nmodel = "claude-opus-5"\neffort = "low"\n'
        'timeout_s = 60\nmax_retries = 1\nendpoint = "reasoning-effort"\n',
    ],
)
def test_an_endpoint_on_another_provider_is_refused(tmp_path: Path, row: str) -> None:
    _fails(tmp_path, row, "endpoint", "only allowed")


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("effort", EFFORTS)
def test_each_style_accepts_only_the_efforts_it_can_express(
    tmp_path: Path, style: str, effort: str
) -> None:
    scorer = _hosted(endpoint=style.replace("_", "-"), effort=effort)
    if effort in ACCEPTED[style]:
        assert _load(tmp_path, scorer).for_role(LlmRole.SCORER).effort == effort
    else:
        _fails(tmp_path, scorer, "effort", repr(effort), style)


@pytest.mark.parametrize("effort", EFFORTS)
def test_an_lmstudio_row_takes_every_effort(tmp_path: Path, effort: str) -> None:
    scorer = _local("SCORER") + f'effort = "{effort}"\n'

    assert _load(tmp_path, scorer).for_role(LlmRole.SCORER).effort == effort


def test_an_ollama_row_may_not_set_an_effort(tmp_path: Path) -> None:
    scorer = _local("SCORER").replace("lmstudio", "ollama") + 'effort = "low"\n'

    _fails(tmp_path, scorer, "effort", "ollama")


def test_an_anthropic_row_may_not_turn_effort_off(tmp_path: Path) -> None:
    scorer = (
        '[roles.SCORER]\nprovider = "anthropic"\nmodel = "claude-opus-5"\neffort = "none"\n'
        "timeout_s = 60\nmax_retries = 1\n"
    )

    _fails(tmp_path, scorer, "effort", "anthropic")


def test_an_unknown_effort_is_refused(tmp_path: Path) -> None:
    _fails(tmp_path, _hosted(effort="max"), "effort")


def test_the_shipped_routing_keeps_every_role_local() -> None:
    config = load_model_config()

    for role in LlmRole:
        assert config.for_role(role).provider.is_local, role
    assert dict(config.endpoints) == {}


def test_only_ollama_and_lmstudio_are_local() -> None:
    assert {p for p in Provider if p.is_local} == {Provider.OLLAMA, Provider.LMSTUDIO}
