"""The mailbox credentials (``key set imap``) and ``companion watch`` (story 2.3)."""

from pathlib import Path

import keyring
import pytest
from keyring.errors import KeyringError
from keyring_double import MemoryKeyring

from companion import __main__ as cli
from companion import key_command, launcher
from companion.keys import (
    IMAP_PASSWORD_ACCOUNT,
    IMAP_USER_ACCOUNT,
    SERVICE,
    ImapCredentialsRejectedError,
    imap_state,
    read_imap_credentials,
    store_imap_credentials,
)
from propulse.config.providers import ProvidersConfigError, load_endpoints
from propulse.config.settings import Settings

ADDRESS = "camille.martin@example.test"
APP_PASSWORD = "abcd efgh ijkl mnop"  # as Google shows it
STORED_PASSWORD = "abcdefghijklmnop"
BASE_ENV = {"PATH": "/usr/bin", "UNRELATED": "kept"}
WATCH_ARGV = [
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main", "watch"),
]


class Prompts:
    """Stands in for ``input`` and ``getpass``: records each prompt and answers in turn."""

    def __init__(self, *answers: str | BaseException) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def providers(tmp_path: Path) -> Path:
    path = tmp_path / "providers.toml"
    path.write_text("", encoding="utf-8")
    return path


def _set_imap(line: Prompts, secret: Prompts, providers: Path) -> int:
    return key_command.key_set(
        "imap",
        backend_factory=keyring.get_keyring,
        read_secret=secret,
        read_line=line,
        providers_path=providers,
    )


# --------------------------------------------------------------------------- keychain items


def test_the_credentials_are_stored_under_their_two_accounts(memory_keyring: MemoryKeyring) -> None:
    store_imap_credentials(memory_keyring, f"  {ADDRESS}\n", APP_PASSWORD)

    assert memory_keyring.items[(SERVICE, IMAP_USER_ACCOUNT)] == ADDRESS
    assert memory_keyring.items[(SERVICE, IMAP_PASSWORD_ACCOUNT)] == STORED_PASSWORD
    assert read_imap_credentials(memory_keyring) == (ADDRESS, STORED_PASSWORD)
    assert imap_state(memory_keyring) == "set"


@pytest.mark.parametrize(
    ("user", "password", "rule"),
    [
        ("not-an-address", APP_PASSWORD, "one e-mail address"),
        ("a b@example.test", APP_PASSWORD, "one e-mail address"),
        (ADDRESS, "   ", "cannot be blank"),
    ],
)
def test_a_value_that_breaks_a_rule_is_refused_and_never_named(
    memory_keyring: MemoryKeyring, user: str, password: str, rule: str
) -> None:
    with pytest.raises(ImapCredentialsRejectedError, match=rule) as raised:
        store_imap_credentials(memory_keyring, user, password)

    assert memory_keyring.items == {}
    assert user not in str(raised.value) or user == ADDRESS


def test_absent_credentials_are_missing_not_an_error(memory_keyring: MemoryKeyring) -> None:
    assert read_imap_credentials(memory_keyring) is None
    assert imap_state(memory_keyring) == "missing"
    memory_keyring.items[(SERVICE, IMAP_USER_ACCOUNT)] = ADDRESS

    assert read_imap_credentials(memory_keyring) is None  # the password is still missing
    assert imap_state(memory_keyring) == "missing"


def test_a_stored_value_that_breaks_a_rule_is_invalid_and_never_named(
    memory_keyring: MemoryKeyring,
) -> None:
    memory_keyring.items[(SERVICE, IMAP_USER_ACCOUNT)] = "not-an-address"
    memory_keyring.items[(SERVICE, IMAP_PASSWORD_ACCOUNT)] = STORED_PASSWORD

    assert imap_state(memory_keyring) == "invalid"
    with pytest.raises(launcher.CustodyError) as raised:
        read_imap_credentials(memory_keyring)
    assert STORED_PASSWORD not in str(raised.value)
    assert "not-an-address" not in str(raised.value)
    assert "key set imap" in raised.value.remedy


def test_a_keychain_failure_is_named_by_type_only(
    memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(service: str, username: str) -> str | None:
        raise KeyringError(f"locked {STORED_PASSWORD}")

    monkeypatch.setattr(memory_keyring, "get_password", locked)

    with pytest.raises(launcher.CustodyError) as raised:
        imap_state(memory_keyring)
    assert STORED_PASSWORD not in str(raised.value)
    assert "KeyringError" in raised.value.problem


def test_a_keychain_write_failure_is_custody_error(
    memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(service: str, username: str, password: str) -> None:
        raise KeyringError("read-only")

    monkeypatch.setattr(memory_keyring, "set_password", refuse)

    with pytest.raises(launcher.CustodyError, match="could not be stored"):
        store_imap_credentials(memory_keyring, ADDRESS, APP_PASSWORD)


def test_imap_is_a_reserved_endpoint_name(tmp_path: Path) -> None:
    path = tmp_path / "providers.toml"
    path.write_text(
        '[endpoints.imap]\nname = "imap"\nbase_url = "https://llm.example.test/v1"\n'
        'structured_mode = "json_object"\nreasoning_style = "none"\ndata_policy = "x"\n',
        encoding="utf-8",
    )

    with pytest.raises(ProvidersConfigError, match="reserved"):
        load_endpoints(path)


# --------------------------------------------------------------------------- key set imap


def test_key_set_imap_asks_the_address_then_the_hidden_password(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line, secret = Prompts(ADDRESS), Prompts(APP_PASSWORD)

    assert _set_imap(line, secret, providers) == key_command.EXIT_OK

    assert line.prompts == [key_command.IMAP_USER_PROMPT]
    assert secret.prompts == [key_command.IMAP_PASSWORD_PROMPT]
    assert memory_keyring.items[(SERVICE, IMAP_PASSWORD_ACCOUNT)] == STORED_PASSWORD
    captured = capsys.readouterr()
    assert captured.err == f"{key_command.IMAP_STORED}\n"
    assert STORED_PASSWORD not in captured.out + captured.err


def test_key_set_imap_refuses_a_bad_address(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _set_imap(Prompts("nobody"), Prompts(APP_PASSWORD), providers)

    assert code == key_command.EXIT_USAGE
    assert memory_keyring.items == {}
    assert "nothing was stored" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        (Prompts(EOFError()), Prompts(APP_PASSWORD)),
        (Prompts(ADDRESS), Prompts(KeyboardInterrupt())),
    ],
)
def test_key_set_imap_stores_nothing_when_input_ends(
    memory_keyring: MemoryKeyring, providers: Path, line: Prompts, secret: Prompts
) -> None:
    assert _set_imap(line, secret, providers) == key_command.EXIT_FAILURE
    assert memory_keyring.items == {}


def test_key_set_imap_names_a_keychain_write_failure(
    memory_keyring: MemoryKeyring,
    providers: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(service: str, username: str, password: str) -> None:
        raise KeyringError("read-only")

    monkeypatch.setattr(memory_keyring, "set_password", refuse)

    code = _set_imap(Prompts(ADDRESS), Prompts(APP_PASSWORD), providers)

    assert code == key_command.EXIT_FAILURE
    assert "Remedy:" in capsys.readouterr().err


def test_key_list_shows_imap(
    memory_keyring: MemoryKeyring, providers: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store_imap_credentials(memory_keyring, ADDRESS, APP_PASSWORD)

    assert key_command.key_list(providers_path=providers) == key_command.EXIT_OK

    assert capsys.readouterr().err.splitlines() == [
        "anthropic  missing",
        "imap       set",
        "langfuse   missing",
    ]


def test_the_command_line_routes_key_set_imap(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_key(args: list[str]) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(key_command, "key", fake_key)

    assert cli.main(["key", "set", "imap"]) == 0
    assert seen == [["set", "imap"]]


# --------------------------------------------------------------------------- start and exec


class Runner:
    def __init__(self) -> None:
        self.envs: list[dict[str, str]] = []

    def __call__(self, argv: list[str], env: dict[str, str], *, stdin: str | None = None) -> int:
        self.envs.append(env)
        return 0


def test_stored_credentials_reach_compose_and_nothing_else(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    store_imap_credentials(memory_keyring, ADDRESS, APP_PASSWORD)
    runner = Runner()

    assert launcher.start(runner=runner, base_env=BASE_ENV) == 0

    [env] = runner.envs
    assert env[launcher.IMAP_USER_VAR] == ADDRESS
    assert env[launcher.IMAP_PASSWORD_VAR] == STORED_PASSWORD
    captured = capsys.readouterr()
    assert STORED_PASSWORD not in captured.out + captured.err


def test_without_credentials_the_start_goes_on_unconfigured(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = Runner()

    assert launcher.start(runner=runner, base_env=BASE_ENV) == 0

    [env] = runner.envs
    assert launcher.IMAP_USER_VAR not in env
    assert launcher.IMAP_PASSWORD_VAR not in env
    assert "Remedy:" not in capsys.readouterr().err


def test_inherited_credentials_are_dropped(memory_keyring: MemoryKeyring) -> None:
    runner = Runner()
    base = {**BASE_ENV, launcher.IMAP_USER_VAR: "x@y.test", launcher.IMAP_PASSWORD_VAR: "shell"}

    assert launcher.start(runner=runner, base_env=base) == 0

    [env] = runner.envs
    assert launcher.IMAP_USER_VAR not in env
    assert launcher.IMAP_PASSWORD_VAR not in env


def test_unreadable_credentials_are_named_and_the_start_goes_on(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_keyring.items[(SERVICE, IMAP_USER_ACCOUNT)] = "not-an-address"
    memory_keyring.items[(SERVICE, IMAP_PASSWORD_ACCOUNT)] = STORED_PASSWORD
    runner = Runner()

    assert launcher.start(runner=runner, base_env=BASE_ENV) == 0

    [env] = runner.envs
    assert launcher.IMAP_PASSWORD_VAR not in env
    err = capsys.readouterr().err
    assert "continuing without the mailbox" in err
    assert STORED_PASSWORD not in err


def test_the_exec_children_never_get_the_credentials() -> None:
    env = launcher.exec_env(
        {**BASE_ENV, launcher.IMAP_USER_VAR: ADDRESS, launcher.IMAP_PASSWORD_VAR: STORED_PASSWORD}
    )

    assert {launcher.IMAP_USER_VAR, launcher.IMAP_PASSWORD_VAR} <= launcher.SECRET_VARS
    assert launcher.IMAP_USER_VAR not in env
    assert launcher.IMAP_PASSWORD_VAR not in env


def test_compose_passes_the_credentials_through_by_name() -> None:
    compose = (Path(launcher.PROJECT_ROOT) / "docker-compose.yml").read_text(encoding="utf-8")

    for name in (launcher.IMAP_USER_VAR, launcher.IMAP_PASSWORD_VAR):
        assert f"      - {name}\n" in compose
        assert f"{name}=" not in compose


def test_the_app_reads_the_credentials_the_companion_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(launcher.IMAP_USER_VAR, ADDRESS)
    monkeypatch.setenv(launcher.IMAP_PASSWORD_VAR, STORED_PASSWORD)

    settings = Settings()

    assert settings.imap_user == ADDRESS
    assert settings.imap_password is not None
    assert settings.imap_password.get_secret_value() == STORED_PASSWORD
    assert STORED_PASSWORD not in repr(settings)


class Recorder:
    def __init__(self) -> None:
        self.runs: list[tuple[list[str], dict[str, str]]] = []

    def probe(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        return 0, "4f2a9c1d\n"

    def run(self, argv: list[str], env: dict[str, str]) -> int:
        self.runs.append((argv, env))
        return 1


def test_watch_execs_in_the_container_with_its_arguments_verbatim() -> None:
    recorder = Recorder()
    base = {**BASE_ENV, launcher.IMAP_PASSWORD_VAR: STORED_PASSWORD}

    code = launcher.watch(["run"], runner=recorder.run, probe=recorder.probe, base_env=base)

    assert code == 1  # the container's own exit code comes back
    [(argv, env)] = recorder.runs
    assert argv == [*WATCH_ARGV, "run"]
    for secret in launcher.SECRET_VARS:
        assert secret not in env


@pytest.mark.parametrize("args", [["watch", "run"], ["watch", "status"]])
def test_the_command_line_passes_watch_through(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    seen: list[list[str]] = []

    def fake_watch(rest: list[str]) -> int:
        seen.append(rest)
        return 7

    monkeypatch.setattr(launcher, "watch", fake_watch)

    assert cli.main(args) == 7
    assert seen == [args[1:]]


@pytest.mark.parametrize("had_previous", [True, False])
def test_a_failed_password_write_restores_the_previous_address(
    memory_keyring: MemoryKeyring, monkeypatch: pytest.MonkeyPatch, had_previous: bool
) -> None:
    if had_previous:
        store_imap_credentials(memory_keyring, "old.address@example.test", "oldpasswordabcd")
    before = dict(memory_keyring.items)
    real_set = memory_keyring.set_password

    def refuse_password(service: str, username: str, password: str) -> None:
        if username == IMAP_PASSWORD_ACCOUNT:
            raise KeyringError("read-only")
        real_set(service, username, password)

    monkeypatch.setattr(memory_keyring, "set_password", refuse_password)

    with pytest.raises(launcher.CustodyError, match="imap-password"):
        store_imap_credentials(memory_keyring, ADDRESS, APP_PASSWORD)

    assert memory_keyring.items == before  # never a new address with the old password
