"""What leaves the machine, and which hosted keys are missing (story 2.12)."""

from pathlib import Path

import pytest

from propulse.config.hosted import (
    HasKey,
    hosted_routes,
    key_name,
    key_presence,
    missing_keys,
)
from propulse.config.models import ModelConfig, ModelRow, load_model_config
from propulse.config.providers import (
    DEFAULT_ANTHROPIC_DATA_POLICY,
    ProvidersConfigError,
    load_endpoints,
)
from propulse.domain.llm import HostedRoute, LlmRole, Provider

ENDPOINT = (
    '[endpoints.acme]\nname = "acme"\nbase_url = "https://api.acme.test/v1"\n'
    'structured_mode = "json_object"\nreasoning_style = "none"\ndata_policy = "acme note"\n'
)
ANTHROPIC_NOTE = '[anthropic]\ndata_policy = "anthropic note"\n'
LOCAL = (
    '[roles.{name}]\nprovider = "lmstudio"\nmodel = "m"\ntimeout_s = 60\nmax_retries = 1\n'
    "temperature = 0.0\nseed = 42\n{fallback}"
)
ACME = (
    '[roles.{name}]\nprovider = "openai_compatible"\nendpoint = "acme"\nmodel = "gpt-x"\n'
    "timeout_s = 60\nmax_retries = 1\n{fallback}"
)
CLOUD = (
    '[roles.{name}]\nprovider = "anthropic"\nmodel = "claude-opus-5"\neffort = "low"\n'
    "timeout_s = 60\nmax_retries = 1\n"
)


def _config(tmp_path: Path, rows: dict[str, str], extra: str = "") -> ModelConfig:
    """Every role local unless ``rows`` overrides it; ``extra`` adds fallback-only rows."""
    providers = tmp_path / "providers.toml"
    providers.write_text(ENDPOINT + ANTHROPIC_NOTE, encoding="utf-8")
    document = [
        rows.get(role.value, LOCAL.format(name=role.value, fallback="")) for role in LlmRole
    ]
    models = tmp_path / "models.toml"
    models.write_text("\n".join([*document, extra]), encoding="utf-8")
    return load_model_config(models, load_endpoints(providers))


def _keys(config: ModelConfig, *, anthropic: str | None = None, acme: str | None = None) -> HasKey:
    environ = {} if acme is None else {"PROPULSE_LLM_KEY_ACME": acme}
    return key_presence(config, anthropic_key=anthropic, environ=environ)


def test_the_shipped_routing_leaves_nothing_without_an_anthropic_key() -> None:
    config = load_model_config()

    assert hosted_routes(config, _keys(config)) == ()
    assert missing_keys(config, _keys(config)) == ()


def test_the_shipped_judge_fallback_is_listed_once_its_key_is_present() -> None:
    config = load_model_config()

    [route] = hosted_routes(config, _keys(config, anthropic="sk-ant-x"))

    assert route == HostedRoute(
        role=LlmRole.JUDGE,
        provider=Provider.ANTHROPIC,
        model="claude-opus-5",
        data_policy=config.anthropic_data_policy,
        fallback=True,
    )
    assert "commercial terms" in route.data_policy


def test_an_own_hosted_row_is_listed_even_without_its_key_and_refuses(tmp_path: Path) -> None:
    config = _config(tmp_path, {"SCORER": ACME.format(name="SCORER", fallback="")})

    [route] = hosted_routes(config, _keys(config))

    assert (route.role, route.provider_label, route.model) == (LlmRole.SCORER, "acme", "gpt-x")
    assert route.data_policy == "acme note"
    assert not route.fallback
    assert missing_keys(config, _keys(config)) == (
        "SCORER is routed to acme but its key is missing: run "
        "uv run python -m companion key set acme",
    )


@pytest.mark.parametrize("value", ["", "  \t"])
def test_a_blank_key_is_missing(tmp_path: Path, value: str) -> None:
    config = _config(tmp_path, {"SCORER": ACME.format(name="SCORER", fallback="")})

    assert len(missing_keys(config, _keys(config, acme=value))) == 1
    assert missing_keys(config, _keys(config, acme="k")) == ()


def test_a_fallback_without_its_key_is_neither_listed_nor_refused(tmp_path: Path) -> None:
    rows = {"JUDGE": LOCAL.format(name="JUDGE", fallback='fallback = "JUDGE_ACME"\n')}
    config = _config(tmp_path, rows, ACME.format(name="JUDGE_ACME", fallback=""))

    assert hosted_routes(config, _keys(config)) == ()
    assert missing_keys(config, _keys(config)) == ()
    [route] = hosted_routes(config, _keys(config, acme="k"))
    assert route.fallback and route.role is LlmRole.JUDGE


def test_an_anthropic_role_names_anthropic_and_its_note(tmp_path: Path) -> None:
    config = _config(tmp_path, {"CV_ADAPTER": CLOUD.format(name="CV_ADAPTER")})
    row = config.for_role(LlmRole.CV_ADAPTER)

    assert key_name(row) == "anthropic"
    [route] = hosted_routes(config, _keys(config))
    assert (route.provider_label, route.data_policy) == ("anthropic", "anthropic note")
    assert missing_keys(config, _keys(config)) == (
        "CV_ADAPTER is routed to anthropic but its key is missing: run "
        "uv run python -m companion key set anthropic",
    )
    assert missing_keys(config, _keys(config, anthropic="sk-ant-x")) == ()


def test_routes_follow_role_then_chain_order(tmp_path: Path) -> None:
    rows = {
        "SCORER": ACME.format(name="SCORER", fallback='fallback = "SCORER_CLOUD"\n'),
        "JUDGE": CLOUD.format(name="JUDGE"),
    }
    config = _config(tmp_path, rows, CLOUD.format(name="SCORER_CLOUD"))

    routes = hosted_routes(config, _keys(config, anthropic="sk-ant-x", acme="k"))

    assert [(r.role.value, r.provider_label, r.fallback) for r in routes] == [
        ("SCORER", "acme", False),
        ("SCORER", "anthropic", True),
        ("JUDGE", "anthropic", False),
    ]


def test_a_local_row_always_has_its_key() -> None:
    config = load_model_config()
    row: ModelRow = config.for_role(LlmRole.SCORER)

    assert _keys(config)(row)


# --------------------------------------------------------------------------- providers.toml


def _providers(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "providers.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_shipped_file_carries_a_neutral_anthropic_note() -> None:
    note = load_endpoints().anthropic_data_policy

    assert note == DEFAULT_ANTHROPIC_DATA_POLICY
    assert "commercial terms" in note
    assert "\n" not in note


def test_without_an_anthropic_table_the_default_note_is_shown(tmp_path: Path) -> None:
    loaded = load_endpoints(_providers(tmp_path, ENDPOINT))

    assert loaded.anthropic_data_policy == DEFAULT_ANTHROPIC_DATA_POLICY


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ('[anthropic]\nnote = "x"\n', "'note'"),
        ('[anthropic]\ndata_policy = "  "\n', "data_policy"),
        ("[anthropic]\ndata_policy = 3\n", "data_policy"),
        ('anthropic = "x"\n', "[anthropic]"),
        ('[anthropic]\ndata_policy = """a\nb"""\n', "one non-empty line"),
    ],
)
def test_an_invalid_anthropic_table_is_named(tmp_path: Path, text: str, named: str) -> None:
    with pytest.raises(ProvidersConfigError) as caught:
        load_endpoints(_providers(tmp_path, text))

    assert named in str(caught.value)


def test_an_anthropic_table_without_a_note_keeps_the_default(tmp_path: Path) -> None:
    loaded = load_endpoints(_providers(tmp_path, "[anthropic]\n"))

    assert loaded.anthropic_data_policy == DEFAULT_ANTHROPIC_DATA_POLICY


@pytest.mark.parametrize("name", ["anthropic", "cache", "ollama", "lmstudio"])
def test_a_reserved_endpoint_name_is_refused(tmp_path: Path, name: str) -> None:
    text = ENDPOINT.replace("acme", name)

    with pytest.raises(ProvidersConfigError) as caught:
        load_endpoints(_providers(tmp_path, text))

    assert f"[endpoints.{name}] name {name!r} is reserved" in str(caught.value)
