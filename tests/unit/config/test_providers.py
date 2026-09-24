"""``providers.toml``: the shipped file declares nothing, and every invalid entry is named."""

from pathlib import Path

import pytest

from propulse.config.models import ModelConfigError
from propulse.config.providers import (
    DEFAULT_PROVIDERS_PATH,
    EndpointConfig,
    ProvidersConfigError,
    key_variable,
    load_endpoints,
)

ADR_PROVIDERS = (
    "openai",
    "gemini",
    "mistral",
    "deepseek",
    "qwen",
    "kimi",
    "glm",
    "openrouter",
    "groq",
)


def endpoint_toml(table: str = "acme", **overrides: object) -> str:
    """One ``[endpoints.<name>]`` table; a ``None`` override drops the key."""
    keys: dict[str, object] = {
        "name": table,
        "base_url": "https://api.acme.example/v1",
        "structured_mode": "strict_schema",
        "reasoning_style": "reasoning_effort",
        "data_policy": "not used for training",
    }
    keys.update(overrides)
    lines = [f"[endpoints.{table}]"]
    lines += [f'{key} = "{value}"' for key, value in keys.items() if value is not None]
    return "\n".join(lines) + "\n"


def _load(tmp_path: Path, text: str) -> EndpointConfig:
    path = tmp_path / "providers.toml"
    path.write_text(text, encoding="utf-8")
    return load_endpoints(path)


def _fails(tmp_path: Path, text: str, *names: str) -> str:
    with pytest.raises(ProvidersConfigError) as caught:
        _load(tmp_path, text)
    message = str(caught.value)
    assert isinstance(caught.value, ModelConfigError)  # boot exits 5 on it
    assert "\n" not in message
    assert message.startswith("providers.toml: ")
    for name in names:
        assert name in message
    return message


def test_the_shipped_file_declares_no_endpoint() -> None:
    assert dict(load_endpoints().endpoints) == {}


def test_the_shipped_file_carries_a_commented_example_per_adr_provider() -> None:
    text = DEFAULT_PROVIDERS_PATH.read_text(encoding="utf-8")

    for name in ADR_PROVIDERS:
        assert f"# [endpoints.{name}]" in text
    commented = [line for line in text.splitlines() if "base_url = " in line]
    assert len(commented) == len(ADR_PROVIDERS)
    assert all(line.startswith('# base_url = "https://') for line in commented)


def test_the_commented_examples_load_when_uncommented(tmp_path: Path) -> None:
    text = DEFAULT_PROVIDERS_PATH.read_text(encoding="utf-8")
    start = text.index("# [endpoints.openai]")
    uncommented = "\n".join(line.removeprefix("# ") for line in text[start:].splitlines())

    endpoints = _load(tmp_path, uncommented)

    assert sorted(endpoints.endpoints) == sorted(ADR_PROVIDERS)


def test_an_endpoint_loads_with_its_path_kept_and_its_trailing_slash_dropped(
    tmp_path: Path,
) -> None:
    text = endpoint_toml(base_url="https://api.acme.example/compat/v1/")

    endpoint = _load(tmp_path, text).endpoints["acme"]

    assert endpoint.base_url == "https://api.acme.example/compat/v1"
    assert endpoint.chat_url == "https://api.acme.example/compat/v1/chat/completions"
    assert endpoint.host == "api.acme.example"
    assert endpoint.max_tokens_field == "max_tokens"
    assert endpoint.key_variable == "PROPULSE_LLM_KEY_ACME"


def test_the_key_variable_upper_cases_and_turns_dashes_into_underscores() -> None:
    assert key_variable("open-router") == "PROPULSE_LLM_KEY_OPEN_ROUTER"


@pytest.mark.parametrize(
    ("overrides", "names"),
    [
        ({"base_url": "http://api.acme.example/v1"}, ("acme", "base_url", "https://")),
        ({"base_url": "https://api.acme.example/v1?x=1"}, ("acme", "base_url", "query")),
        ({"base_url": "https://api.acme.example/v1#top"}, ("acme", "base_url", "fragment")),
        ({"base_url": "https://user:pw@api.acme.example/v1"}, ("acme", "credentials")),
        ({"base_url": "https:///v1"}, ("acme", "host")),
        ({"base_url": "https://api.acme.example:99999/v1"}, ("acme", "base_url")),
        ({"base_url": "not a url"}, ("acme", "base_url")),
        ({"structured_mode": "grammar"}, ("acme", "structured_mode")),
        ({"reasoning_style": "budget"}, ("acme", "reasoning_style")),
        ({"max_tokens_field": "max_output"}, ("acme", "max_tokens_field")),
        ({"data_policy": None}, ("acme", "data_policy", "required")),
        ({"name": "other"}, ("acme", "name")),
        ({"surprise": "1"}, ("acme", "surprise")),
    ],
)
def test_every_invalid_entry_is_named(
    tmp_path: Path, overrides: dict[str, object], names: tuple[str, ...]
) -> None:
    _fails(tmp_path, endpoint_toml(**overrides), *names)


@pytest.mark.parametrize("name", ["Acme", "1acme", "ac_me"])
def test_a_name_must_be_a_lowercase_slug(tmp_path: Path, name: str) -> None:
    _fails(tmp_path, endpoint_toml(name), "name")


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("surprise = 1\n", ("surprise",)),
        ("endpoints = 3\n", ("[endpoints]",)),
        ("[endpoints]\nacme = 3\n", ("acme",)),
        ("[endpoints\n", ("TOML",)),
    ],
)
def test_an_invalid_file_is_named(tmp_path: Path, text: str, names: tuple[str, ...]) -> None:
    _fails(tmp_path, text, *names)


def test_a_missing_or_non_utf8_file_names_the_remedy(tmp_path: Path) -> None:
    with pytest.raises(ProvidersConfigError, match="restore the file"):
        load_endpoints(tmp_path / "providers.toml")
    path = tmp_path / "providers.toml"
    path.write_bytes(b"# \xff\n")
    with pytest.raises(ProvidersConfigError, match="UTF-8"):
        load_endpoints(path)
