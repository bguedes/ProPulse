"""Boot refuses (exit 5) an invalid ``providers.toml`` or an unusable hosted row, naming it."""

from pathlib import Path

import pytest

from propulse import main as entry
from propulse.config.settings import DB_FILE_NAME
from propulse.domain.llm import LlmRole
from tests.unit.test_main_serve import Probe, Serve, data_dir

__all__ = ["data_dir"]  # the fixture, imported for these tests

ENDPOINT = (
    '[endpoints.acme]\nname = "acme"\nbase_url = "{url}"\n'
    'structured_mode = "json_object"\nreasoning_style = "{style}"\n'
    'data_policy = "test only"\n'
)
LOCAL = (
    '[roles.{name}]\nprovider = "lmstudio"\nmodel = "m"\ntimeout_s = 60\nmax_retries = 1\n'
    "temperature = 0.0\nseed = 42\n"
)
HOSTED = (
    '[roles.SCORER]\nprovider = "openai_compatible"\nendpoint = "{endpoint}"\nmodel = "gpt-x"\n'
    "timeout_s = 60\nmax_retries = 1\n{effort}"
)
PRICED = 'eur_per_usd = 1\n[models."acme:gpt-x"]\ninput_per_mtok = 1\noutput_per_mtok = 2\n'


def _files(
    root: Path,
    *,
    url: str = "https://api.acme.test/v1",
    style: str = "reasoning_effort",
    endpoint: str = "acme",
    effort: str = "",
    pricing: str = PRICED,
) -> dict[str, Path]:
    rows = [LOCAL.format(name=role.value) for role in LlmRole if role is not LlmRole.SCORER]
    rows.append(HOSTED.format(endpoint=endpoint, effort=effort))
    paths = {
        "providers_path": root / "providers.toml",
        "models_path": root / "models.toml",
        "pricing_path": root / "pricing.toml",
    }
    paths["providers_path"].write_text(ENDPOINT.format(url=url, style=style), encoding="utf-8")
    paths["models_path"].write_text("\n".join(rows), encoding="utf-8")
    paths["pricing_path"].write_text(pricing, encoding="utf-8")
    return paths


@pytest.mark.parametrize(
    ("overrides", "named"),
    [
        ({"url": "http://api.acme.test/v1"}, ("providers.toml", "[endpoints.acme]", "https")),
        ({"endpoint": "nowhere"}, ("models.toml", "[roles.SCORER]", "nowhere")),
        ({"style": "thinking", "effort": 'effort = "low"\n'}, ("[roles.SCORER]", "effort")),
        ({"pricing": "eur_per_usd = 1\n"}, ("pricing.toml", "acme:gpt-x", "[roles.SCORER]")),
    ],
)
def test_an_unusable_hosted_configuration_exits_5_before_any_store(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    overrides: dict[str, str],
    named: tuple[str, ...],
) -> None:
    serve = Serve()
    paths = _files(tmp_path_factory.mktemp("config"), **overrides)

    assert entry.main(serve, probe=Probe(), **paths) == entry.EXIT_MODEL_CONFIG_INVALID

    assert serve.apps == []
    assert not (data_dir / DB_FILE_NAME).exists()
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    for name in named:
        assert name in err


def test_the_gate_command_refuses_an_invalid_providers_file(
    data_dir: Path, capsys: pytest.CaptureFixture[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    paths = _files(tmp_path_factory.mktemp("config"), url="https://api.acme.test/v1?k=1")

    code = entry.main(
        Serve(),
        argv=["gate"],
        probe=Probe(),
        models_path=paths["models_path"],
        providers_path=paths["providers_path"],
    )

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    assert "[endpoints.acme]" in capsys.readouterr().err


def test_a_valid_hosted_row_boots_and_serves(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    serve = Serve()
    paths = _files(tmp_path_factory.mktemp("config"), effort='effort = "none"\n')

    assert entry.main(serve, probe=Probe(), **paths) == entry.EXIT_OK
    assert len(serve.apps) == 1


class ReachedError(Exception):
    """The command got past its routing: the client was used."""


class _OfferClient:
    def score(self, *args: object, **kwargs: object) -> None:
        raise ReachedError

    def close(self) -> None:
        """Nothing to release."""


def _no_cv_client() -> None:
    raise ReachedError


@pytest.mark.parametrize(
    ("argv", "factory"),
    [
        (["cv", "import", "--yes"], {"cv_client": _no_cv_client}),
        (["offer", "score", "1"], {"offer_client": _OfferClient}),
    ],
)
def test_the_cv_and_offer_commands_read_the_endpoints_from_the_providers_path(
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    factory: dict[str, object],
) -> None:
    paths = _files(tmp_path_factory.mktemp("config"))
    routing = {"models_path": paths["models_path"], "providers_path": paths["providers_path"]}

    with pytest.raises(ReachedError):  # the hosted row's endpoint was found in the given file
        entry.main(argv=argv, **routing, **factory)  # type: ignore[arg-type]

    empty = tmp_path_factory.mktemp("empty") / "providers.toml"
    empty.write_text("# nothing declared\n", encoding="utf-8")
    elsewhere = {**routing, "providers_path": empty}
    assert entry.main(argv=argv, **elsewhere, **factory) == 1  # type: ignore[arg-type]
    assert "'acme', which providers.toml does not declare" in capsys.readouterr().err
