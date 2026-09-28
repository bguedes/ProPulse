"""Boot refuses (exit 5) an invalid ``providers.toml`` or an unusable hosted row, naming it.

Story 2.12: a role whose own row is hosted refuses boot without its key, naming the
``companion key set`` command; the roles that leave the machine are listed at every start, by
``gate``, on the gate page and in ``GET /api/gate``; no key ever reaches an output.
"""

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from propulse import main as entry
from propulse.adapters.store import AuditLogRow, build_engine
from propulse.config.settings import DB_FILE_NAME
from propulse.domain.llm import LlmRole
from tests.fixtures.boot import VALID_KEY, CaptureServe, Probe, inference_env
from tests.fixtures.hosted import KEY_VAR, LOCAL, PRICED, SENTINEL, hosted_files

MISSING_LINE = (
    "SCORER is routed to acme but its key is missing: run uv run python -m companion key set acme\n"
)
NOTE = "test only"


@pytest.fixture
def data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A keyed data directory, the CV expected in its inbox, and a test inference URL."""
    return inference_env(monkeypatch, tmp_path)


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
    serve = CaptureServe()
    paths = hosted_files(tmp_path_factory.mktemp("config"), **overrides)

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
    paths = hosted_files(tmp_path_factory.mktemp("config"), url="https://api.acme.test/v1?k=1")

    code = entry.main(
        CaptureServe(),
        argv=["gate"],
        probe=Probe(),
        models_path=paths["models_path"],
        providers_path=paths["providers_path"],
    )

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    assert "[endpoints.acme]" in capsys.readouterr().err


def test_a_valid_hosted_row_boots_and_serves(
    data_dir: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_VAR, SENTINEL)
    serve = CaptureServe()
    paths = hosted_files(tmp_path_factory.mktemp("config"), effort='effort = "none"\n')

    assert entry.main(serve, probe=Probe(), **paths) == entry.EXIT_OK
    assert len(serve.apps) == 1


@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_hosted_role_without_its_key_exits_5_before_any_store(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    value: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv(KEY_VAR, raising=False)
    else:
        monkeypatch.setenv(KEY_VAR, value)
    serve = CaptureServe()
    paths = hosted_files(tmp_path_factory.mktemp("config"))

    assert entry.main(serve, probe=Probe(), **paths) == entry.EXIT_MODEL_CONFIG_INVALID

    assert serve.apps == []
    assert not (data_dir / DB_FILE_NAME).exists()
    captured = capsys.readouterr()
    assert captured.err == MISSING_LINE
    assert captured.out == ""


def test_the_gate_command_refuses_a_hosted_role_without_its_key(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(KEY_VAR, raising=False)
    paths = hosted_files(tmp_path_factory.mktemp("config"))

    code = entry.main(
        CaptureServe(),
        argv=["gate"],
        probe=Probe(),
        models_path=paths["models_path"],
        providers_path=paths["providers_path"],
    )

    assert code == entry.EXIT_MODEL_CONFIG_INVALID
    assert capsys.readouterr().err == MISSING_LINE
    assert not (data_dir / DB_FILE_NAME).exists()


def test_every_role_missing_its_key_gets_its_own_line(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(KEY_VAR, raising=False)
    monkeypatch.delenv("PROPULSE_ANTHROPIC_API_KEY", raising=False)
    root = tmp_path_factory.mktemp("config")
    paths = hosted_files(root)
    judge = (
        '[roles.JUDGE]\nprovider = "anthropic"\nmodel = "claude-opus-5"\neffort = "low"\n'
        "timeout_s = 60\nmax_retries = 1\n"
    )
    rows = paths["models_path"].read_text(encoding="utf-8")
    start = rows.index("[roles.JUDGE]")
    end = rows.index("[roles.", start + 1)
    paths["models_path"].write_text(rows[:start] + judge + "\n" + rows[end:], encoding="utf-8")
    pricing = PRICED + (
        '[models."claude-opus-5"]\ninput_per_mtok = 5\noutput_per_mtok = 25\n'
        "cache_read_per_mtok = 0.5\ncache_write_per_mtok = 6.25\n"
    )
    paths["pricing_path"].write_text(pricing, encoding="utf-8")

    assert entry.main(CaptureServe(), probe=Probe(), **paths) == entry.EXIT_MODEL_CONFIG_INVALID

    assert capsys.readouterr().err.splitlines() == [
        MISSING_LINE.strip(),
        "JUDGE is routed to anthropic but its key is missing: run "
        "uv run python -m companion key set anthropic",
    ]


def test_a_fallback_without_its_key_boots_and_is_not_listed(
    data_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PROPULSE_ANTHROPIC_API_KEY", raising=False)
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe()) == entry.EXIT_OK  # shipped: JUDGE -> JUDGE_CLOUD

    assert "Roles that leave the machine: none - everything runs locally" in (
        capsys.readouterr().out.splitlines()
    )
    assert serve.client().get("/api/gate").json()["data"]["hosted"] == []


def test_a_fallback_with_its_key_is_listed_as_a_fallback(
    data_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROPULSE_ANTHROPIC_API_KEY", "sk-ant-sentinel")
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe()) == entry.EXIT_OK

    out = capsys.readouterr().out.splitlines()
    [line] = [item for item in out if item.startswith("  JUDGE ")]
    assert line.startswith("  JUDGE -> anthropic | claude-opus-5 (fallback) | Anthropic API")
    [route] = serve.client().get("/api/gate").json()["data"]["hosted"]
    assert route["role"] == "JUDGE"
    assert route["fallback"] is True


def _audit_text(data_dir: Path) -> str:
    engine = build_engine(data_dir / DB_FILE_NAME, VALID_KEY)
    try:
        with Session(engine) as session:
            rows = session.scalars(select(AuditLogRow)).all()
            return json.dumps([[row.event, row.payload, row.detail] for row in rows])
    finally:
        engine.dispose()


def test_a_hosted_role_is_listed_everywhere_and_its_key_nowhere(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(KEY_VAR, SENTINEL)
    serve = CaptureServe()
    paths = hosted_files(tmp_path_factory.mktemp("config"))
    expected = f"  SCORER -> acme | gpt-x | {NOTE}"

    assert entry.main(serve, probe=Probe(), **paths) == entry.EXIT_OK
    started = capsys.readouterr()
    assert started.out.splitlines()[-2:] == ["Roles that leave the machine:", expected]

    client = serve.client()
    [route] = client.get("/api/gate").json()["data"]["hosted"]
    assert route == {
        "role": "SCORER",
        "provider": "openai_compatible",
        "endpoint": "acme",
        "model": "gpt-x",
        "data_policy": NOTE,
        "fallback": False,
        "provider_label": "acme",
    }
    page = client.get("/").text
    assert "Roles that leave the machine" in page
    assert "SCORER → acme · gpt-x" in page
    assert NOTE in page

    code = entry.main(
        CaptureServe(),
        argv=["gate"],
        probe=Probe(),
        models_path=paths["models_path"],
        providers_path=paths["providers_path"],
    )
    assert code == entry.EXIT_NOT_GREEN  # no CV in the inbox
    gated = capsys.readouterr()
    assert gated.out.splitlines()[-2:] == ["Roles that leave the machine:", expected]

    everything = started.out + started.err + gated.out + gated.err + page + _audit_text(data_dir)
    assert SENTINEL not in everything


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
    paths = hosted_files(tmp_path_factory.mktemp("config"))
    routing = {"models_path": paths["models_path"], "providers_path": paths["providers_path"]}

    with pytest.raises(ReachedError):  # the hosted row's endpoint was found in the given file
        entry.main(argv=argv, **routing, **factory)  # type: ignore[arg-type]

    empty = tmp_path_factory.mktemp("empty") / "providers.toml"
    empty.write_text("# nothing declared\n", encoding="utf-8")
    elsewhere = {**routing, "providers_path": empty}
    assert entry.main(argv=argv, **elsewhere, **factory) == 1  # type: ignore[arg-type]
    assert "'acme', which providers.toml does not declare" in capsys.readouterr().err


def test_a_keychain_failure_serves_the_keychain_page_not_the_key_refusal(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_KEYCHAIN_STATUS", "unavailable")
    monkeypatch.delenv(KEY_VAR, raising=False)
    serve = CaptureServe()
    paths = hosted_files(tmp_path_factory.mktemp("config"))

    assert entry.main(serve, probe=Probe(), **paths) == entry.EXIT_OK

    [check, *_] = serve.client().get("/api/gate").json()["data"]["checks"]
    assert (check["precondition"], check["outcome"]) == ("keychain", "fail")
    assert "key set" not in capsys.readouterr().err
    assert not (data_dir / DB_FILE_NAME).exists()

    code = entry.main(
        CaptureServe(),
        argv=["gate"],
        probe=Probe(),
        models_path=paths["models_path"],
        providers_path=paths["providers_path"],
    )

    assert code == entry.EXIT_NOT_GREEN
    captured = capsys.readouterr()
    assert captured.out.startswith("keychain: fail - ")
    assert "key set" not in captured.err


def test_an_anthropic_role_without_its_key_refuses_boot_naming_key_set_anthropic(
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PROPULSE_ANTHROPIC_API_KEY", raising=False)
    root = tmp_path_factory.mktemp("config")
    rows = [LOCAL.format(name=role.value) for role in LlmRole if role is not LlmRole.CV_ADAPTER]
    rows.append(
        '[roles.CV_ADAPTER]\nprovider = "anthropic"\nmodel = "claude-opus-5"\neffort = "low"\n'
        "timeout_s = 60\nmax_retries = 1\n"
    )
    models = root / "models.toml"
    models.write_text("\n".join(rows), encoding="utf-8")
    serve = CaptureServe()

    assert entry.main(serve, probe=Probe(), models_path=models) == entry.EXIT_MODEL_CONFIG_INVALID

    assert serve.apps == []
    assert not (data_dir / DB_FILE_NAME).exists()
    assert capsys.readouterr().err == (
        "CV_ADAPTER is routed to anthropic but its key is missing: run "
        "uv run python -m companion key set anthropic\n"
    )
