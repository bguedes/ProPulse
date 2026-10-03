"""``key set <endpoint>`` and ``key list``: provider keys in the OS keychain (story 2.12)."""

from pathlib import Path

import pytest
from keyring.backends import fail
from keyring.errors import KeyringError
from keyring_double import MemoryKeyring

from companion import __main__ as cli
from companion import key_command
from companion.keys import (
    ANTHROPIC_KEY_ACCOUNT,
    SERVICE,
    llm_key_account,
    llm_key_state,
    read_llm_key,
)

KEY = "sk-or-v1-sentinel-7c2e"
ANTHROPIC_KEY = "sk-ant-api03-sentinel"
PROVIDERS = (
    '[endpoints.openrouter]\nname = "openrouter"\nbase_url = "https://openrouter.ai/api/v1"\n'
    'structured_mode = "strict_schema"\nreasoning_style = "reasoning_effort"\n'
    'data_policy = "an aggregator"\n'
    '[endpoints.my-llm]\nname = "my-llm"\nbase_url = "https://llm.example.test/v1"\n'
    'structured_mode = "json_object"\nreasoning_style = "none"\ndata_policy = "test"\n'
)


@pytest.fixture
def providers(tmp_path: Path) -> Path:
    path = tmp_path / "providers.toml"
    path.write_text(PROVIDERS, encoding="utf-8")
    return path


class Secret:
    """Stands in for getpass: records the prompt and returns the typed key."""

    def __init__(self, value: str | BaseException) -> None:
        self.value = value
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


def _set(name: str, secret: Secret, providers: Path, backend: object = None) -> int:
    factory = (lambda: backend) if backend is not None else key_command.keyring.get_keyring
    return key_command.key_set(
        name,
        backend_factory=factory,  # type: ignore[arg-type]
        read_secret=secret,
        providers_path=providers,
    )


def test_set_stores_the_key_under_its_endpoint_account_and_never_echoes_it(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = Secret(f"  {KEY}\n")

    assert _set("openrouter", secret, providers) == key_command.EXIT_OK

    assert memory_keyring.items[(SERVICE, "llm-key-openrouter")] == KEY
    assert secret.prompts == ["API key for openrouter (input hidden): "]
    captured = capsys.readouterr()
    assert captured.err == "key stored for openrouter\n"
    assert KEY not in captured.out + captured.err


def test_anthropic_keeps_its_existing_account(
    memory_keyring: MemoryKeyring, providers: Path
) -> None:
    assert _set("anthropic", Secret(ANTHROPIC_KEY), providers) == key_command.EXIT_OK

    assert memory_keyring.items == {(SERVICE, ANTHROPIC_KEY_ACCOUNT): ANTHROPIC_KEY}
    assert llm_key_account("anthropic") == ANTHROPIC_KEY_ACCOUNT
    assert llm_key_account("my-llm") == "llm-key-my-llm"


def test_an_anthropic_key_must_start_with_its_prefix(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _set("anthropic", Secret(KEY), providers) == key_command.EXIT_USAGE

    assert memory_keyring.items == {}
    err = capsys.readouterr().err
    assert "sk-ant-" in err
    assert KEY not in err


def test_an_undeclared_endpoint_writes_nothing_and_names_the_declared_ones(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = Secret(KEY)

    assert _set("nope", secret, providers) == key_command.EXIT_USAGE

    assert memory_keyring.items == {}
    assert secret.prompts == []  # refused before asking
    err = capsys.readouterr().err
    assert "'nope' is not a declared endpoint" in err
    assert "openrouter, my-llm, anthropic" in err


@pytest.mark.parametrize("typed", ["", "   ", "a b", "sk-or\tx"])
def test_a_blank_or_spaced_key_writes_nothing_and_names_the_rule(
    memory_keyring: MemoryKeyring,
    providers: Path,
    capsys: pytest.CaptureFixture[str],
    typed: str,
) -> None:
    assert _set("openrouter", Secret(typed), providers) == key_command.EXIT_USAGE

    assert memory_keyring.items == {}
    assert memory_keyring.writes == 0
    err = capsys.readouterr().err
    assert "cannot be blank or contain whitespace" in err
    if typed.strip():
        assert typed not in err


def test_an_unsafe_backend_writes_nothing_and_names_the_custody_remedy(
    providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Plaintext(MemoryKeyring):
        """Not on the OS-keychain allowlist."""

    backend = Plaintext()
    secret = Secret(KEY)

    assert _set("openrouter", secret, providers, backend) == key_command.EXIT_FAILURE

    assert backend.items == {}
    assert secret.prompts == []
    assert "is not an OS keychain" in capsys.readouterr().err


def test_a_backend_that_cannot_load_is_named(
    providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> MemoryKeyring:
        raise RuntimeError("no backend")

    code = key_command.key_set(
        "openrouter", backend_factory=broken, read_secret=Secret(KEY), providers_path=providers
    )

    assert code == key_command.EXIT_FAILURE
    assert "could not be loaded (RuntimeError)" in capsys.readouterr().err


def test_a_failing_keychain_write_is_named_without_the_key(
    memory_keyring: MemoryKeyring,
    providers: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(service: str, username: str, password: str) -> None:
        raise KeyringError("locked")

    monkeypatch.setattr(memory_keyring, "set_password", refuse)

    assert _set("openrouter", Secret(KEY), providers) == key_command.EXIT_FAILURE

    err = capsys.readouterr().err
    assert "could not be stored in propulse/llm-key-openrouter (KeyringError)" in err
    assert KEY not in err


def test_ending_input_stores_nothing(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _set("openrouter", Secret(EOFError()), providers) == key_command.EXIT_FAILURE

    assert memory_keyring.items == {}
    assert "nothing was stored" in capsys.readouterr().err


def test_an_invalid_providers_file_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "providers.toml"
    broken.write_text("[endpoints.x]\nname = 1\n", encoding="utf-8")

    assert _set("x", Secret(KEY), broken) == key_command.EXIT_FAILURE
    assert "providers.toml" in capsys.readouterr().err


def test_list_marks_each_endpoint_and_anthropic_set_missing_or_invalid(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_keyring.items[(SERVICE, "llm-key-openrouter")] = KEY
    memory_keyring.items[(SERVICE, "llm-key-my-llm")] = "   "
    memory_keyring.items[(SERVICE, ANTHROPIC_KEY_ACCOUNT)] = "not-an-anthropic key"

    code = key_command.key_list(providers_path=providers)

    assert code == key_command.EXIT_OK
    err = capsys.readouterr().err
    assert err.splitlines() == [
        "openrouter  set",
        "my-llm      missing",
        "anthropic   invalid",  # stored, but the start would refuse it
        "imap        missing",
        "langfuse    missing",
    ]
    assert KEY not in err
    assert "not-an-anthropic" not in err


def test_list_refuses_an_unsafe_backend(
    providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = key_command.key_list(backend_factory=fail.Keyring, providers_path=providers)

    assert code == key_command.EXIT_FAILURE
    assert "Remedy:" in capsys.readouterr().err


def test_list_names_an_unreadable_item(
    memory_keyring: MemoryKeyring,
    providers: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(service: str, username: str) -> str | None:
        raise KeyringError("locked")

    monkeypatch.setattr(memory_keyring, "get_password", refuse)

    assert key_command.key_list(providers_path=providers) == key_command.EXIT_FAILURE
    assert "could not be read (KeyringError)" in capsys.readouterr().err


def test_the_cli_dispatches_key_locally_and_never_to_the_container(
    memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch, providers: Path
) -> None:
    calls: list[list[str]] = []

    def run(args: list[str]) -> int:
        calls.append(list(args))
        return 0

    monkeypatch.setattr(key_command, "key", run)
    monkeypatch.setattr(cli.launcher, "exec_in_app", lambda *a, **k: pytest.fail("passed on"))

    assert cli.main(["key", "set", "openrouter"]) == 0
    assert cli.main(["key", "list"]) == 0
    assert calls == [["set", "openrouter"], ["list"]]


def test_the_key_command_parses_its_arguments(
    memory_keyring: MemoryKeyring, providers: Path
) -> None:
    secret = Secret(KEY)

    code = key_command.key(["set", "openrouter"], read_secret=secret, providers_path=providers)

    assert code == key_command.EXIT_OK
    assert llm_key_state(memory_keyring, "openrouter") == "set"
    assert key_command.key(["list"], providers_path=providers) == key_command.EXIT_OK
    with pytest.raises(SystemExit) as caught:
        key_command.key(["set"], providers_path=providers)
    assert caught.value.code == 2


def test_a_key_is_never_an_argument() -> None:
    with pytest.raises(SystemExit) as caught:
        key_command.key(["set", "openrouter", KEY])

    assert caught.value.code == 2


def test_read_llm_key_strips_and_refuses_a_spaced_value(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, "llm-key-openrouter")] = f" {KEY} "
    assert read_llm_key(memory_keyring, "openrouter") == KEY

    memory_keyring.items[(SERVICE, "llm-key-openrouter")] = "two words"
    with pytest.raises(Exception, match="does not hold an API key") as raised:
        read_llm_key(memory_keyring, "openrouter")
    assert "two words" not in str(raised.value)

    memory_keyring.items[(SERVICE, "llm-key-openrouter")] = ""
    assert read_llm_key(memory_keyring, "openrouter") is None


def test_an_endpoint_named_anthropic_is_refused_and_nothing_is_stored(
    memory_keyring: MemoryKeyring, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "providers.toml"
    path.write_text(PROVIDERS.replace("my-llm", "anthropic"), encoding="utf-8")

    assert _set("anthropic", Secret(ANTHROPIC_KEY), path) == key_command.EXIT_FAILURE
    assert key_command.key_list(providers_path=path) == key_command.EXIT_FAILURE

    assert memory_keyring.items == {}
    assert "[endpoints.anthropic] name 'anthropic' is reserved" in capsys.readouterr().err
