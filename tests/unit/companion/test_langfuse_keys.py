"""The Langfuse keys (``key set langfuse``) and how ``start`` passes them (story 4.8, AD-14)."""

from pathlib import Path

import keyring
import pytest
from keyring.errors import KeyringError
from keyring_double import MemoryKeyring

from companion import key_command, launcher
from companion.keys import (
    LANGFUSE_PUBLIC_ACCOUNT,
    LANGFUSE_SECRET_ACCOUNT,
    SERVICE,
    CustodyError,
    LangfuseKeysRejectedError,
    langfuse_state,
    read_langfuse_keys,
    store_langfuse_keys,
)
from propulse.config import settings as app_settings
from propulse.config.providers import ProvidersConfigError, load_endpoints

PUBLIC = "pk-lf-1234-sentinel"
SECRET = "sk-lf-5678-sentinel"
URL = "http://host.docker.internal:3000/api/public/otel"
BASE_ENV = {"PATH": "/usr/bin", "UNRELATED": "kept"}
OVERRIDE_HEAD = "services:\n  propulse:\n    environment:\n"


class Prompts:
    """Stands in for ``getpass``: records each prompt and answers in turn."""

    def __init__(self, *answers: str | BaseException) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class StdinRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str], str | None]] = []

    def __call__(self, argv: list[str], env: dict[str, str], *, stdin: str | None = None) -> int:
        self.calls.append((argv, env, stdin))
        return 0


@pytest.fixture
def providers(tmp_path: Path) -> Path:
    path = tmp_path / "providers.toml"
    path.write_text("", encoding="utf-8")
    return path


@pytest.fixture
def no_env_file(tmp_path: Path) -> Path:
    return tmp_path / "absent.env"


def _set(secret: Prompts, providers: Path) -> int:
    return key_command.key_set(
        "langfuse",
        backend_factory=keyring.get_keyring,
        read_secret=secret,
        providers_path=providers,
    )


def _start(
    runner: StdinRunner, providers: Path, env_file: Path, base: dict[str, str] | None = None
) -> int:
    return launcher.start(
        runner=runner,
        base_env=BASE_ENV if base is None else base,
        providers_path=providers,
        env_file=env_file,
    )


# --------------------------------------------------------------------------- custody


def test_the_keys_are_stored_stripped_read_back_and_set(memory_keyring: MemoryKeyring) -> None:
    store_langfuse_keys(memory_keyring, f"  {PUBLIC}\n", f" {SECRET} ")

    assert memory_keyring.items[(SERVICE, LANGFUSE_PUBLIC_ACCOUNT)] == PUBLIC
    assert memory_keyring.items[(SERVICE, LANGFUSE_SECRET_ACCOUNT)] == SECRET
    assert read_langfuse_keys(memory_keyring) == (PUBLIC, SECRET)
    assert langfuse_state(memory_keyring) == "set"


@pytest.mark.parametrize(
    ("public", "secret"),
    [
        (SECRET, PUBLIC),  # swapped
        ("", SECRET),
        (PUBLIC, "sk-lf-"),
        ("pk-lf-a b", SECRET),
        (PUBLIC, "secret"),
    ],
)
def test_keys_that_break_the_rule_are_refused_and_never_echoed(
    memory_keyring: MemoryKeyring, public: str, secret: str
) -> None:
    with pytest.raises(LangfuseKeysRejectedError) as raised:
        store_langfuse_keys(memory_keyring, public, secret)

    assert memory_keyring.writes == 0
    assert SECRET not in str(raised.value) and "pk-lf-a" not in str(raised.value)


def test_missing_or_half_stored_keys_read_as_missing(memory_keyring: MemoryKeyring) -> None:
    assert read_langfuse_keys(memory_keyring) is None
    assert langfuse_state(memory_keyring) == "missing"
    memory_keyring.items[(SERVICE, LANGFUSE_PUBLIC_ACCOUNT)] = PUBLIC

    assert read_langfuse_keys(memory_keyring) is None
    assert langfuse_state(memory_keyring) == "missing"


def test_a_stored_value_that_breaks_the_rule_is_invalid(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, LANGFUSE_PUBLIC_ACCOUNT)] = SECRET
    memory_keyring.items[(SERVICE, LANGFUSE_SECRET_ACCOUNT)] = SECRET

    assert langfuse_state(memory_keyring) == "invalid"
    with pytest.raises(CustodyError) as raised:
        read_langfuse_keys(memory_keyring)
    assert "key set langfuse" in raised.value.remedy
    assert SECRET not in str(raised.value)


def test_a_failed_second_write_puts_the_first_item_back(
    memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory_keyring.items[(SERVICE, LANGFUSE_PUBLIC_ACCOUNT)] = "pk-lf-old"
    real_set = memory_keyring.set_password

    def failing_set(service: str, username: str, password: str) -> None:
        if username == LANGFUSE_SECRET_ACCOUNT:
            raise KeyringError("locked")
        real_set(service, username, password)

    monkeypatch.setattr(memory_keyring, "set_password", failing_set)

    with pytest.raises(CustodyError, match="could not be stored"):
        store_langfuse_keys(memory_keyring, PUBLIC, SECRET)
    assert memory_keyring.items[(SERVICE, LANGFUSE_PUBLIC_ACCOUNT)] == "pk-lf-old"
    assert (SERVICE, LANGFUSE_SECRET_ACCOUNT) not in memory_keyring.items


def test_langfuse_is_a_reserved_endpoint_name(tmp_path: Path) -> None:
    path = tmp_path / "providers.toml"
    path.write_text(
        '[endpoints.langfuse]\nname = "langfuse"\nbase_url = "https://llm.example.test/v1"\n'
        'structured_mode = "json_object"\nreasoning_style = "none"\ndata_policy = "x"\n',
        encoding="utf-8",
    )

    with pytest.raises(ProvidersConfigError, match="reserved"):
        load_endpoints(path)


# --------------------------------------------------------------------------- key set langfuse


def test_key_set_langfuse_asks_both_keys_hidden_then_stores_them(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = Prompts(PUBLIC, SECRET)

    assert _set(secret, providers) == key_command.EXIT_OK

    assert secret.prompts == [
        key_command.LANGFUSE_PUBLIC_PROMPT,
        key_command.LANGFUSE_SECRET_PROMPT,
    ]
    assert read_langfuse_keys(memory_keyring) == (PUBLIC, SECRET)
    captured = capsys.readouterr()
    assert key_command.LANGFUSE_STORED in captured.err
    assert PUBLIC not in captured.out + captured.err
    assert SECRET not in captured.out + captured.err


def test_key_set_langfuse_refuses_a_bad_pair_with_exit_2(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _set(Prompts(SECRET, PUBLIC), providers) == key_command.EXIT_USAGE

    assert memory_keyring.writes == 0
    err = capsys.readouterr().err
    assert "nothing was stored" in err and SECRET not in err


def test_key_set_langfuse_stops_when_input_ends(
    memory_keyring: MemoryKeyring, providers: Path
) -> None:
    assert _set(Prompts(PUBLIC, EOFError()), providers) == key_command.EXIT_FAILURE
    assert memory_keyring.writes == 0


def test_key_set_langfuse_names_a_keychain_failure(
    memory_keyring: MemoryKeyring,
    providers: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failing_set(service: str, username: str, password: str) -> None:
        raise KeyringError("locked")

    monkeypatch.setattr(memory_keyring, "set_password", failing_set)

    assert _set(Prompts(PUBLIC, SECRET), providers) == key_command.EXIT_FAILURE
    assert "Remedy:" in capsys.readouterr().err


def test_key_list_shows_langfuse(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store_langfuse_keys(memory_keyring, PUBLIC, SECRET)

    assert key_command.key_list(providers_path=providers) == key_command.EXIT_OK

    lines = capsys.readouterr().err.splitlines()
    assert "langfuse   set" in lines


# --------------------------------------------------------------------------- start


def test_with_the_url_the_keys_reach_compose_by_env_and_their_names_by_stdin(
    memory_keyring: MemoryKeyring,
    providers: Path,
    no_env_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store_langfuse_keys(memory_keyring, PUBLIC, SECRET)
    runner = StdinRunner()

    assert _start(runner, providers, no_env_file, {**BASE_ENV, launcher.TRACES_URL_VAR: URL}) == 0

    [(argv, env, override)] = runner.calls
    assert argv == list(launcher.COMPOSE_OVERRIDE_ARGV)
    assert env[launcher.LANGFUSE_PUBLIC_KEY_VAR] == PUBLIC
    assert env[launcher.LANGFUSE_SECRET_KEY_VAR] == SECRET
    assert env[launcher.TRACES_URL_VAR] == URL
    assert override == (
        OVERRIDE_HEAD
        + "      - PROPULSE_LANGFUSE_PUBLIC_KEY\n      - PROPULSE_LANGFUSE_SECRET_KEY\n"
    )
    captured = capsys.readouterr()
    assert SECRET not in captured.out + captured.err + (override or "")
    assert SECRET not in " ".join(argv)


def test_without_the_url_the_keys_are_never_read(
    memory_keyring: MemoryKeyring, providers: Path, no_env_file: Path
) -> None:
    store_langfuse_keys(memory_keyring, PUBLIC, SECRET)
    reads: list[str] = []
    real_get = memory_keyring.get_password

    def recording_get(service: str, username: str) -> str | None:
        reads.append(username)
        return real_get(service, username)

    memory_keyring.get_password = recording_get  # type: ignore[method-assign]
    runner = StdinRunner()

    assert _start(runner, providers, no_env_file) == 0

    [(argv, env, override)] = runner.calls
    assert argv == list(launcher.COMPOSE_ARGV)
    assert override is None
    assert not launcher.LANGFUSE_KEY_VARS & set(env)
    assert LANGFUSE_PUBLIC_ACCOUNT not in reads and LANGFUSE_SECRET_ACCOUNT not in reads


def test_a_url_set_only_in_the_env_file_counts(
    memory_keyring: MemoryKeyring, providers: Path, tmp_path: Path
) -> None:
    store_langfuse_keys(memory_keyring, PUBLIC, SECRET)
    env_file = tmp_path / ".env"
    env_file.write_text(f"# tracing\nPROPULSE_TRACES_URL = '{URL}'\n", encoding="utf-8")
    runner = StdinRunner()

    assert _start(runner, providers, env_file) == 0

    [(_, env, _)] = runner.calls
    assert env[launcher.LANGFUSE_SECRET_KEY_VAR] == SECRET


@pytest.mark.parametrize("text", ["PROPULSE_TRACES_URL=\n", "PROPULSE_TRACES_URL=''\n", "# x\n"])
def test_an_empty_url_in_the_env_file_does_not_count(tmp_path: Path, text: str) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")

    assert not launcher.tracing_requested(BASE_ENV, env_file)
    assert not launcher.tracing_requested(BASE_ENV, tmp_path)  # unreadable: a directory


def test_inherited_langfuse_keys_are_dropped_before_compose_and_exec(
    memory_keyring: MemoryKeyring, providers: Path, no_env_file: Path
) -> None:
    base = {**BASE_ENV, launcher.LANGFUSE_SECRET_KEY_VAR: "leak"}
    runner = StdinRunner()

    assert _start(runner, providers, no_env_file, base) == 0

    [(_, env, _)] = runner.calls
    assert "leak" not in env.values()
    assert launcher.LANGFUSE_SECRET_KEY_VAR not in launcher.exec_env(base)
    assert launcher.LANGFUSE_KEY_VARS <= launcher.SECRET_VARS


def test_unreadable_keys_are_named_and_the_start_goes_on_untraced(
    memory_keyring: MemoryKeyring,
    providers: Path,
    no_env_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    memory_keyring.items[(SERVICE, LANGFUSE_PUBLIC_ACCOUNT)] = SECRET  # breaks the rule
    memory_keyring.items[(SERVICE, LANGFUSE_SECRET_ACCOUNT)] = SECRET
    runner = StdinRunner()

    assert _start(runner, providers, no_env_file, {**BASE_ENV, launcher.TRACES_URL_VAR: URL}) == 0

    [(_, env, override)] = runner.calls
    assert not launcher.LANGFUSE_KEY_VARS & set(env)
    assert override is None
    err = capsys.readouterr().err
    assert "continuing without tracing" in err and SECRET not in err


def test_the_override_takes_langfuse_names_and_nothing_else() -> None:
    text = launcher.compose_override(
        ["PROPULSE_LANGFUSE_SECRET_KEY", "PROPULSE_LLM_KEY_A", "PROPULSE_LANGFUSE_PUBLIC_KEY"]
    )

    assert text.splitlines()[3:] == [
        "      - PROPULSE_LANGFUSE_PUBLIC_KEY",
        "      - PROPULSE_LANGFUSE_SECRET_KEY",
        "      - PROPULSE_LLM_KEY_A",
    ]
    with pytest.raises(ValueError, match="Langfuse"):
        launcher.compose_override(["PROPULSE_TRACES_URL"])


def test_the_variable_names_match_the_app_settings() -> None:
    assert launcher.LANGFUSE_PUBLIC_KEY_VAR == app_settings.LANGFUSE_PUBLIC_KEY_VAR
    assert launcher.LANGFUSE_SECRET_KEY_VAR == app_settings.LANGFUSE_SECRET_KEY_VAR
    assert launcher.TRACES_URL_VAR == app_settings.TRACES_URL_VAR


def test_a_shell_variable_wins_over_the_env_file_even_empty(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"PROPULSE_TRACES_URL={URL}\n", encoding="utf-8")

    assert not launcher.tracing_requested({launcher.TRACES_URL_VAR: ""}, env_file)
    assert not launcher.tracing_requested({launcher.TRACES_URL_VAR: "  "}, env_file)
    assert launcher.tracing_requested(BASE_ENV, env_file)


@pytest.mark.parametrize(
    ("text", "requested"),
    [
        (f"export PROPULSE_TRACES_URL={URL}\n", True),
        ("PROPULSE_TRACES_URL= # set me later\n", False),
        (f"PROPULSE_TRACES_URL={URL} # Langfuse\n", True),
        (f"PROPULSE_TRACES_URL={URL}\nPROPULSE_TRACES_URL=\n", False),  # the last one wins
        (f"PROPULSE_TRACES_URL=\nPROPULSE_TRACES_URL={URL}\n", True),
        ("PROPULSE_TRACES_URL=' '\n", False),
        ('PROPULSE_TRACES_URL="http://localhost:3000/otel #x"\n', True),
    ],
)
def test_the_env_file_is_read_as_compose_reads_it(
    tmp_path: Path, text: str, requested: bool
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")

    assert launcher.tracing_requested(BASE_ENV, env_file) is requested
