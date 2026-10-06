"""``start``: key, token and URL reach Compose through the child env only, and nowhere else."""

import http.client
import inspect
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import keyring
import platformdirs
import pytest
from fake_browser import FakeLauncher, FakePage, fixture_pages
from keyring.backend import KeyringBackend
from keyring.backends import fail
from keyring.errors import KeyringError
from keyring_double import MemoryKeyring

from companion import __main__ as cli
from companion import launcher
from companion.driver import EMPLOYER_ATS, REFUSE_ALL
from companion.driver._driver import HANDED_OVER_CLOSING
from companion.keys import (
    ANTHROPIC_KEY_ACCOUNT,
    DB_KEY_ACCOUNT,
    SERVICE,
    KeyMissingForExistingDbError,
    get_or_create_db_key,
)
from companion.protocol import LOOPBACK
from propulse.adapters.export.cv_file import OFFERS_DIR
from propulse.api import server
from propulse.config.settings import DB_FILE_NAME, Settings
from propulse.domain.driver import CHANNEL_REMEDY
from propulse.main import KEYCHAIN_STATUS_REMEDIES
from tests.fixtures.forms.server import admit_loopback
from tests.unit.companion.support import DownRecorder

URL = re.compile(r"http://host\.docker\.internal:(\d+)")
BASE_ENV = {"PATH": "/usr/bin", "UNRELATED": "kept"}


class RecordingRunner:
    """Stands in for Compose: records each call and probes the live protocol server."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.calls: list[tuple[Any, dict[str, str]]] = []
        self.probes: list[tuple[int, dict[str, Any]]] = []

    def __call__(self, argv: list[str], env: dict[str, str]) -> int:
        self.calls.append((argv, env))
        if launcher.URL_VAR not in env:  # error mode: no protocol server to probe
            return self.exit_code
        match = URL.fullmatch(env[launcher.URL_VAR])
        assert match is not None
        connection = http.client.HTTPConnection(LOOPBACK, int(match.group(1)), timeout=5)
        try:
            connection.request(
                "GET",
                "/ops/status",
                headers={"Authorization": f"Bearer {env[launcher.TOKEN_VAR]}"},
            )
            response = connection.getresponse()
            self.probes.append((response.status, json.loads(response.read())))
        finally:
            connection.close()
        return self.exit_code


class RaisingRunner:
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.port: int | None = None

    def __call__(self, argv: list[str], env: dict[str, str]) -> int:
        match = URL.fullmatch(env[launcher.URL_VAR])
        assert match is not None
        self.port = int(match.group(1))
        raise self.error


def _start(
    runner: launcher.ComposeRunner,
    backend_factory: launcher.BackendFactory = keyring.get_keyring,
) -> int:
    return launcher.start(runner=runner, backend_factory=backend_factory, base_env=BASE_ENV)


def test_first_start_creates_the_key_and_passes_it_in_env(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = RecordingRunner()

    assert _start(runner) == 0

    key = memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)]
    assert re.fullmatch(r"[0-9a-f]{64}", key)
    assert len(memory_keyring.items) == 1
    [(argv, env)] = runner.calls
    assert type(argv) is list
    assert argv == ["docker", "compose", "up", "--build", "--exit-code-from", "propulse"]
    assert env[launcher.DB_KEY_VAR] == key
    assert len(env[launcher.TOKEN_VAR]) >= 43
    assert URL.fullmatch(env[launcher.URL_VAR])
    assert env["UNRELATED"] == "kept"
    captured = capsys.readouterr()
    for secret in (key, env[launcher.TOKEN_VAR]):
        assert secret not in captured.out
        assert secret not in captured.err
    assert captured.out == ""


def test_protocol_is_live_while_compose_runs(memory_keyring: MemoryKeyring) -> None:
    runner = RecordingRunner()

    _start(runner)

    assert runner.probes == [
        (
            200,
            {
                "ok": True,
                "data": {"status": "running", "protocol": 2, "handed_over": []},
                "error": None,
                "meta": {"operation": "status"},
            },
        )
    ]


def test_later_start_reuses_key_and_mints_a_new_token(memory_keyring: MemoryKeyring) -> None:
    runner = RecordingRunner()

    _start(runner)
    _start(runner)

    (_, first), (_, second) = runner.calls
    assert first[launcher.DB_KEY_VAR] == second[launcher.DB_KEY_VAR]
    assert first[launcher.TOKEN_VAR] != second[launcher.TOKEN_VAR]
    assert len(memory_keyring.items) == 1
    assert memory_keyring.writes == 1


def test_compose_exit_code_is_returned_and_base_env_untouched(
    memory_keyring: MemoryKeyring,
) -> None:
    base = dict(BASE_ENV)

    assert launcher.start(runner=RecordingRunner(exit_code=17), base_env=base) == 17
    assert base == BASE_ENV


def _raising_factory(error: BaseException) -> launcher.BackendFactory:
    def factory() -> KeyringBackend:
        raise error

    return factory


def _assert_error_mode(runner: RecordingRunner, status: str) -> dict[str, str]:
    [(argv, env)] = runner.calls
    assert argv == list(launcher.COMPOSE_ARGV)
    assert launcher.DB_KEY_VAR not in env
    assert env[launcher.KEYCHAIN_STATUS_VAR] == status
    # Error mode serves only the gate page: no token is minted and no protocol server runs.
    assert launcher.TOKEN_VAR not in env
    assert launcher.URL_VAR not in env
    return env


@pytest.mark.parametrize(
    ("backend_factory", "status"),
    [
        (fail.Keyring, "unsafe_backend"),
        (_raising_factory(KeyringError("no backend")), "unavailable"),
        (_raising_factory(ImportError("no module named nowhere")), "unavailable"),
        (_raising_factory(AttributeError("module has no attribute Nope")), "unavailable"),
        (_raising_factory(RuntimeError("no recommended backend")), "unavailable"),
    ],
    ids=["fail-backend", "keyring-error", "import-error", "attribute-error", "runtime-error"],
)
def test_unusable_keychain_prints_the_remedy_then_runs_compose_without_a_key(
    memory_keyring: MemoryKeyring,
    capsys: pytest.CaptureFixture[str],
    backend_factory: launcher.BackendFactory,
    status: str,
) -> None:
    runner = RecordingRunner(exit_code=0)

    assert _start(runner, backend_factory=backend_factory) == launcher.EXIT_FAILURE

    _assert_error_mode(runner, status)
    assert memory_keyring.items == {}
    err = capsys.readouterr().err
    assert "Remedy:" in err
    assert err.index("Remedy:") < err.index("starting Compose")
    assert f"without a key ({status})" in err


def test_error_mode_drops_a_key_inherited_from_the_parent(memory_keyring: MemoryKeyring) -> None:
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner,
        backend_factory=fail.Keyring,
        base_env={**BASE_ENV, launcher.DB_KEY_VAR: "ab" * 32},
    )

    assert code == launcher.EXIT_FAILURE
    _assert_error_mode(runner, "unsafe_backend")


def test_a_key_clears_a_keychain_status_inherited_from_the_parent(
    memory_keyring: MemoryKeyring,
) -> None:
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.KEYCHAIN_STATUS_VAR: "unavailable"}
    )

    assert code == 0
    [(_, env)] = runner.calls
    assert launcher.KEYCHAIN_STATUS_VAR not in env
    assert env[launcher.DB_KEY_VAR] == memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)]


class PyWinTypesError(Exception):
    """Stands in for ``pywintypes.error``, which is not a ``KeyringError``."""


@pytest.mark.parametrize(
    "error",
    [KeyringError("locked"), PyWinTypesError(1312, "CredRead", "detail")],
    ids=["keyring-error", "pywintypes-error"],
)
def test_keyring_read_error_runs_compose_in_error_mode(
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    def broken(service: str, username: str) -> str | None:
        raise error

    monkeypatch.setattr(memory_keyring, "get_password", broken)
    runner = RecordingRunner()

    assert _start(runner) == launcher.EXIT_FAILURE
    _assert_error_mode(runner, "unavailable")
    assert memory_keyring.writes == 0
    assert "Remedy:" in capsys.readouterr().err


def test_ctrl_c_stops_the_server(memory_keyring: MemoryKeyring) -> None:
    runner = RaisingRunner(KeyboardInterrupt())

    assert _start(runner) == launcher.EXIT_INTERRUPTED

    assert runner.port is not None
    with pytest.raises(OSError):
        http.client.HTTPConnection(LOOPBACK, runner.port, timeout=2).connect()


def test_missing_docker_names_a_remedy(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _start(RaisingRunner(FileNotFoundError("docker"))) == 1

    assert "Docker Desktop" in capsys.readouterr().err


def test_ctrl_c_during_the_keychain_step_exits_130(capsys: pytest.CaptureFixture[str]) -> None:
    runner = RecordingRunner()

    code = _start(runner, backend_factory=_raising_factory(KeyboardInterrupt()))

    assert code == launcher.EXIT_INTERRUPTED
    assert runner.calls == []
    assert "stopped" not in capsys.readouterr().err


def test_bind_failure_names_a_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse_bind(token: str, operations: object) -> object:
        raise OSError("address in use")

    monkeypatch.setattr(launcher, "CompanionServer", refuse_bind)
    runner = RecordingRunner()

    assert _start(runner) == 1

    assert runner.calls == []
    err = capsys.readouterr().err
    assert "Remedy:" in err
    assert "stopped" not in err


def test_compose_permission_error_names_a_remedy(capsys: pytest.CaptureFixture[str]) -> None:
    runner = RaisingRunner(PermissionError("denied"))

    assert _start(runner) == 1

    assert runner.port is not None
    assert "PermissionError" in capsys.readouterr().err
    with pytest.raises(OSError):
        http.client.HTTPConnection(LOOPBACK, runner.port, timeout=2).connect()


class FakePopen:
    """A context-manager Popen whose ``wait`` is interrupted ``interrupts`` times, then exits."""

    instances: list["FakePopen"] = []
    interrupts = 0

    def __init__(self, argv: list[str], *, env: dict[str, str], cwd: Path) -> None:
        self.argv = argv
        self.env = env
        self.cwd = cwd
        self.waits = 0
        FakePopen.instances.append(self)

    def __enter__(self) -> "FakePopen":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def wait(self) -> int:
        self.waits += 1
        if self.waits <= FakePopen.interrupts:
            raise KeyboardInterrupt
        return 0


@pytest.mark.parametrize("interrupts", [0, 1, 2])
def test_run_compose_keeps_waiting_through_ctrl_c(
    monkeypatch: pytest.MonkeyPatch, interrupts: int
) -> None:
    monkeypatch.setattr(FakePopen, "instances", [])
    monkeypatch.setattr(FakePopen, "interrupts", interrupts)
    monkeypatch.setattr(launcher.subprocess, "Popen", FakePopen)

    assert launcher.run_compose(["docker", "compose", "up"], {"K": "v"}) == 0

    [child] = FakePopen.instances
    assert child.waits == interrupts + 1
    assert child.argv == ["docker", "compose", "up"]
    assert child.env == {"K": "v"}
    assert child.cwd == launcher.PROJECT_ROOT


def test_start_writes_no_file(
    memory_keyring: MemoryKeyring, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    _start(RecordingRunner())

    assert list(tmp_path.iterdir()) == []


def test_run_compose_passes_argv_and_env_without_a_shell() -> None:
    probe = (
        "import os, sys; "
        "sys.exit(0 if os.environ.get('PROPULSE_DB_KEY') == 'k' and len(sys.argv) == 2 else 3)"
    )

    code = launcher.run_compose(
        [sys.executable, "-c", probe, "a b; echo injected"],
        {**os.environ, "PROPULSE_DB_KEY": "k"},
    )

    assert code == 0


def test_cli_start_dispatches_to_the_launcher(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "start", lambda **_: 5)

    assert cli.main(["start"]) == 5


def test_cli_without_a_command_prints_its_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert "getting started:" in capsys.readouterr().out


REAL_DEFAULT_HOST_DATA_DIR = launcher.default_host_data_dir


def test_default_host_data_dir_is_the_platformdirs_user_data_dir() -> None:
    expected = Path(platformdirs.user_data_dir("ProPulse", appauthor=False))

    assert REAL_DEFAULT_HOST_DATA_DIR() == expected


def test_host_data_dir_defaults_to_platformdirs_and_is_created(
    memory_keyring: MemoryKeyring, default_host_data_dir: Path
) -> None:
    runner = RecordingRunner()
    assert not default_host_data_dir.exists()

    assert _start(runner) == 0

    [(_, env)] = runner.calls
    assert env[launcher.HOST_DATA_DIR_VAR] == str(default_host_data_dir)
    assert default_host_data_dir.is_dir()
    assert list(default_host_data_dir.iterdir()) == []


def test_host_data_dir_override_wins(
    memory_keyring: MemoryKeyring, default_host_data_dir: Path, tmp_path: Path
) -> None:
    override = tmp_path / "nested" / "data"
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: str(override)}
    )

    assert code == 0
    [(_, env)] = runner.calls
    assert env[launcher.HOST_DATA_DIR_VAR] == str(override)
    assert env[launcher.DB_KEY_VAR] == memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)]
    assert override.is_dir()
    assert list(override.iterdir()) == []
    assert not default_host_data_dir.exists()


@pytest.mark.parametrize("blank", ["", "   ", "\t \n"], ids=["empty", "spaces", "whitespace"])
def test_blank_override_falls_back_to_the_default(default_host_data_dir: Path, blank: str) -> None:
    resolved = launcher.resolve_host_data_dir({launcher.HOST_DATA_DIR_VAR: blank})

    assert resolved == default_host_data_dir


def test_relative_override_is_made_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    resolved = launcher.resolve_host_data_dir({launcher.HOST_DATA_DIR_VAR: " rel/data "})

    assert resolved.is_absolute()
    assert resolved == (tmp_path / "rel" / "data").resolve()


def test_home_override_is_expanded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))

    resolved = launcher.resolve_host_data_dir({launcher.HOST_DATA_DIR_VAR: "~/propulse-data"})

    assert resolved == (tmp_path / "propulse-data").resolve()


def test_db_file_name_matches_the_app_settings() -> None:
    assert launcher.DB_FILE_NAME == DB_FILE_NAME


def test_keychain_statuses_match_the_app_remedies() -> None:
    assert set(KEYCHAIN_STATUS_REMEDIES) == launcher.KEYCHAIN_STATUSES


@pytest.mark.parametrize(
    ("db_key", "status"),
    [(None, None), ("ab" * 32, "unavailable"), (None, "not-a-code")],
    ids=["neither", "both", "unknown-code"],
)
def test_compose_env_refuses_an_inconsistent_key_and_status(
    db_key: str | None, status: str | None, tmp_path: Path
) -> None:
    with pytest.raises(ValueError):
        launcher.compose_env(
            BASE_ENV, db_key=db_key, token="t", port=1, host_data_dir=tmp_path, status=status
        )


def test_existing_host_data_dir_is_reused_untouched(
    memory_keyring: MemoryKeyring, tmp_path: Path
) -> None:
    memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] = "ab" * 32
    existing = tmp_path / "data"
    existing.mkdir()
    (existing / DB_FILE_NAME).write_bytes(b"ciphertext")
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: str(existing)}
    )

    assert code == 0
    assert runner.calls[0][1][launcher.DB_KEY_VAR] == "ab" * 32
    assert (existing / DB_FILE_NAME).read_bytes() == b"ciphertext"


def test_missing_key_over_an_existing_database_never_mints_one(
    memory_keyring: MemoryKeyring, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = tmp_path / "data"
    existing.mkdir()
    (existing / DB_FILE_NAME).write_bytes(b"ciphertext")
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: str(existing)}
    )

    assert code == launcher.EXIT_FAILURE
    env = _assert_error_mode(runner, "key_missing_for_existing_db")
    assert env[launcher.HOST_DATA_DIR_VAR] == str(existing)
    assert memory_keyring.items == {}
    assert memory_keyring.writes == 0
    err = capsys.readouterr().err
    assert (
        "Remedy: restore the original propulse/db-key keychain item; ProPulse will not create "
        "a new key over an existing database"
    ) in err
    assert str(tmp_path) not in err
    assert (existing / DB_FILE_NAME).read_bytes() == b"ciphertext"


def test_uncreatable_host_data_dir_never_invokes_compose(
    memory_keyring: MemoryKeyring, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("", encoding="utf-8")
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: str(blocker / "data")}
    )

    assert code == launcher.EXIT_FAILURE
    assert runner.calls == []
    err = capsys.readouterr().err
    assert "Remedy:" in err
    assert launcher.HOST_DATA_DIR_VAR in err
    assert str(tmp_path) not in err
    assert "stopped" not in err
    assert memory_keyring.writes == 0


def test_an_error_mode_run_keeps_a_non_zero_compose_code(memory_keyring: MemoryKeyring) -> None:
    runner = RecordingRunner(exit_code=17)

    assert _start(runner, backend_factory=fail.Keyring) == 17


def test_the_app_url_matches_the_server() -> None:
    assert launcher.APP_URL == server.APP_URL == f"http://127.0.0.1:{server.PORT}"


def test_the_missing_key_remedy_matches_the_app_page(memory_keyring: MemoryKeyring) -> None:
    with pytest.raises(KeyMissingForExistingDbError) as raised:
        get_or_create_db_key(memory_keyring, may_create=False)

    app_remedy = KEYCHAIN_STATUS_REMEDIES[launcher.STATUS_KEY_MISSING_FOR_EXISTING_DB]
    assert raised.value.remedy in app_remedy
    assert raised.value.problem in app_remedy


# --------------------------------------------------------------------------- optional cloud key

CLOUD_KEY = "sk-ant-api03-test"


def test_a_cloud_key_in_the_keychain_reaches_compose_and_nothing_else(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_keyring.items[(SERVICE, ANTHROPIC_KEY_ACCOUNT)] = CLOUD_KEY
    runner = RecordingRunner()

    assert _start(runner) == 0

    [(_, env)] = runner.calls
    assert env[launcher.ANTHROPIC_KEY_VAR] == CLOUD_KEY
    assert memory_keyring.items[(SERVICE, ANTHROPIC_KEY_ACCOUNT)] == CLOUD_KEY
    captured = capsys.readouterr()
    assert CLOUD_KEY not in captured.out + captured.err


def test_no_cloud_key_is_neither_created_nor_an_error(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = RecordingRunner()

    assert _start(runner) == 0

    [(_, env)] = runner.calls
    assert launcher.ANTHROPIC_KEY_VAR not in env
    assert (SERVICE, ANTHROPIC_KEY_ACCOUNT) not in memory_keyring.items
    assert "Remedy:" not in capsys.readouterr().err


def test_a_cloud_key_inherited_from_the_parent_is_dropped(memory_keyring: MemoryKeyring) -> None:
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.ANTHROPIC_KEY_VAR: "from-the-shell"}
    )

    assert code == 0
    [(_, env)] = runner.calls
    assert launcher.ANTHROPIC_KEY_VAR not in env


def test_an_unreadable_cloud_key_is_named_and_the_start_goes_on(
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real_get = memory_keyring.get_password

    def flaky(service: str, username: str) -> str | None:
        if username == ANTHROPIC_KEY_ACCOUNT:
            raise KeyringError("locked")
        return real_get(service, username)

    monkeypatch.setattr(memory_keyring, "get_password", flaky)
    runner = RecordingRunner()

    assert _start(runner) == 0

    [(_, env)] = runner.calls
    assert launcher.ANTHROPIC_KEY_VAR not in env
    assert env[launcher.DB_KEY_VAR]
    err = capsys.readouterr().err
    assert "continuing without cloud models" in err


class UnlistedKeyring(MemoryKeyring):
    """Readable, but not on the OS-keychain allowlist: custody must refuse it before any read."""

    def __init__(self) -> None:
        super().__init__()
        self.reads: list[tuple[str, str]] = []

    def get_password(self, service: str, username: str) -> str | None:
        self.reads.append((service, username))
        return super().get_password(service, username)


def test_an_unsafe_backend_is_never_read_for_the_cloud_key() -> None:
    backend = UnlistedKeyring()
    backend.items[(SERVICE, ANTHROPIC_KEY_ACCOUNT)] = CLOUD_KEY
    runner = RecordingRunner()

    assert _start(runner, backend_factory=lambda: backend) == launcher.EXIT_FAILURE

    [(_, env)] = runner.calls
    assert launcher.ANTHROPIC_KEY_VAR not in env
    assert CLOUD_KEY not in env.values()
    assert (SERVICE, ANTHROPIC_KEY_ACCOUNT) not in backend.reads
    assert backend.reads == []


@pytest.mark.parametrize("stored", ["not-a-key", "sk-ant-two words", "  sk-ant-\tx"])
def test_a_malformed_cloud_key_is_named_and_never_passed(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str], stored: str
) -> None:
    memory_keyring.items[(SERVICE, ANTHROPIC_KEY_ACCOUNT)] = stored
    runner = RecordingRunner()

    assert _start(runner) == 0

    [(_, env)] = runner.calls
    assert launcher.ANTHROPIC_KEY_VAR not in env
    err = capsys.readouterr().err
    assert "continuing without cloud models" in err
    assert "sk-ant-" in err
    assert stored.strip() not in err


def test_a_padded_cloud_key_is_passed_stripped(memory_keyring: MemoryKeyring) -> None:
    memory_keyring.items[(SERVICE, ANTHROPIC_KEY_ACCOUNT)] = f"  {CLOUD_KEY}\n"
    runner = RecordingRunner()

    assert _start(runner) == 0

    [(_, env)] = runner.calls
    assert env[launcher.ANTHROPIC_KEY_VAR] == CLOUD_KEY


def test_the_cloud_key_is_a_secret_the_exec_children_never_get() -> None:
    env = launcher.exec_env({**BASE_ENV, launcher.ANTHROPIC_KEY_VAR: CLOUD_KEY})

    assert launcher.ANTHROPIC_KEY_VAR in launcher.SECRET_VARS
    assert launcher.ANTHROPIC_KEY_VAR not in env


def test_compose_passes_the_cloud_key_through_by_name() -> None:
    compose = (Path(launcher.PROJECT_ROOT) / "docker-compose.yml").read_text(encoding="utf-8")

    assert f"      - {launcher.ANTHROPIC_KEY_VAR}\n" in compose
    assert f"{launcher.ANTHROPIC_KEY_VAR}=" not in compose


def test_the_app_reads_the_cloud_key_the_companion_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(launcher.ANTHROPIC_KEY_VAR, CLOUD_KEY)

    key = Settings().anthropic_api_key

    assert key is not None
    assert key.get_secret_value() == CLOUD_KEY
    assert CLOUD_KEY not in repr(Settings())


# --------------------------------------------------------------------------- endpoint keys (2.12)

ENDPOINT_KEY = "sk-or-v1-sentinel-9b4e"
ENDPOINTS = (
    '[endpoints.openrouter]\nname = "openrouter"\nbase_url = "https://openrouter.ai/api/v1"\n'
    'structured_mode = "strict_schema"\nreasoning_style = "reasoning_effort"\n'
    'data_policy = "an aggregator"\n'
    '[endpoints.my-llm]\nname = "my-llm"\nbase_url = "https://llm.example.test/v1"\n'
    'structured_mode = "json_object"\nreasoning_style = "none"\ndata_policy = "test"\n'
)


class StdinRunner:
    """Stands in for Compose up: records the argv, the env and the override piped on stdin."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str], str | None]] = []

    def __call__(self, argv: list[str], env: dict[str, str], *, stdin: str | None = None) -> int:
        self.calls.append((argv, env, stdin))
        return 0


@pytest.fixture
def endpoints(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("config") / "providers.toml"
    path.write_text(ENDPOINTS, encoding="utf-8")
    return path


def _start_with(runner: StdinRunner, providers: Path, base: dict[str, str] | None = None) -> int:
    return launcher.start(runner=runner, base_env=base or BASE_ENV, providers_path=providers)


def test_a_stored_endpoint_key_reaches_compose_by_env_and_its_name_by_stdin(
    memory_keyring: MemoryKeyring, endpoints: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_keyring.items[(SERVICE, "llm-key-openrouter")] = ENDPOINT_KEY
    runner = StdinRunner()

    assert _start_with(runner, endpoints) == 0

    [(argv, env, override)] = runner.calls
    assert argv == [*launcher.COMPOSE_OVERRIDE_ARGV]
    assert argv[:6] == ["docker", "compose", "-f", "docker-compose.yml", "-f", "-"]
    assert argv[6:] == list(launcher.COMPOSE_ARGV[2:])
    assert env["PROPULSE_LLM_KEY_OPENROUTER"] == ENDPOINT_KEY
    assert "PROPULSE_LLM_KEY_MY_LLM" not in env  # no key stored for it
    assert override == (
        "services:\n  propulse:\n    environment:\n      - PROPULSE_LLM_KEY_OPENROUTER\n"
    )
    captured = capsys.readouterr()
    assert ENDPOINT_KEY not in captured.out + captured.err + (override or "")
    assert ENDPOINT_KEY not in " ".join(argv)


def test_without_endpoint_keys_compose_runs_as_before(
    memory_keyring: MemoryKeyring, endpoints: Path
) -> None:
    runner = StdinRunner()

    assert _start_with(runner, endpoints) == 0

    [(argv, env, override)] = runner.calls
    assert argv == list(launcher.COMPOSE_ARGV)
    assert override is None
    assert not any(launcher.is_llm_key_var(name) for name in env)


def test_an_inherited_endpoint_key_is_stripped_before_compose_and_exec(
    memory_keyring: MemoryKeyring, endpoints: Path
) -> None:
    base = {**BASE_ENV, "PROPULSE_LLM_KEY_X": "leak", "PROPULSE_LLM_KEY_OPENROUTER": "leak"}
    runner = StdinRunner()

    assert _start_with(runner, endpoints, base) == 0

    [(_, env, _)] = runner.calls
    assert "PROPULSE_LLM_KEY_X" not in env
    assert "PROPULSE_LLM_KEY_OPENROUTER" not in env
    assert "leak" not in env.values()
    exec_children = launcher.exec_env(base)
    assert not any(launcher.is_llm_key_var(name) for name in exec_children)


def test_an_unreadable_endpoint_key_is_named_and_the_start_goes_on(
    memory_keyring: MemoryKeyring,
    endpoints: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    memory_keyring.items[(SERVICE, "llm-key-my-llm")] = ENDPOINT_KEY
    real_get = memory_keyring.get_password

    def flaky(service: str, username: str) -> str | None:
        if username == "llm-key-openrouter":
            raise KeyringError("locked")
        return real_get(service, username)

    monkeypatch.setattr(memory_keyring, "get_password", flaky)
    runner = StdinRunner()

    assert _start_with(runner, endpoints) == 0

    [(_, env, override)] = runner.calls
    assert "PROPULSE_LLM_KEY_OPENROUTER" not in env
    assert env["PROPULSE_LLM_KEY_MY_LLM"] == ENDPOINT_KEY
    assert override is not None and "PROPULSE_LLM_KEY_MY_LLM" in override
    err = capsys.readouterr().err
    assert "llm-key-openrouter could not be read (KeyringError); continuing without it" in err
    assert ENDPOINT_KEY not in err


def test_a_malformed_endpoint_key_is_named_and_never_passed(
    memory_keyring: MemoryKeyring, endpoints: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    memory_keyring.items[(SERVICE, "llm-key-openrouter")] = "two words"
    runner = StdinRunner()

    assert _start_with(runner, endpoints) == 0

    [(_, env, _)] = runner.calls
    assert "PROPULSE_LLM_KEY_OPENROUTER" not in env
    err = capsys.readouterr().err
    assert "key set openrouter" in err
    assert "two words" not in err


def test_an_invalid_providers_file_starts_without_endpoint_keys(
    memory_keyring: MemoryKeyring,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    broken = tmp_path_factory.mktemp("broken") / "providers.toml"
    broken.write_text("not toml [", encoding="utf-8")
    runner = StdinRunner()

    assert _start_with(runner, broken) == 0

    [(argv, _, override)] = runner.calls
    assert argv == list(launcher.COMPOSE_ARGV)
    assert override is None
    assert "continuing without provider keys" in capsys.readouterr().err


def test_an_unsafe_backend_is_never_read_for_endpoint_keys(endpoints: Path) -> None:
    backend = UnlistedKeyring()
    backend.items[(SERVICE, "llm-key-openrouter")] = ENDPOINT_KEY
    runner = StdinRunner()

    code = launcher.start(
        runner=runner, backend_factory=lambda: backend, base_env=BASE_ENV, providers_path=endpoints
    )

    assert code == launcher.EXIT_FAILURE
    [(_, env, override)] = runner.calls
    assert ENDPOINT_KEY not in env.values()
    assert override is None
    assert backend.reads == []


def test_the_override_holds_names_only() -> None:
    text = launcher.compose_override(["PROPULSE_LLM_KEY_B", "PROPULSE_LLM_KEY_A"])

    assert text.splitlines() == [
        "services:",
        "  propulse:",
        "    environment:",
        "      - PROPULSE_LLM_KEY_A",
        "      - PROPULSE_LLM_KEY_B",
    ]
    assert "=" not in text
    with pytest.raises(ValueError, match="PROPULSE_LLM_KEY_"):
        launcher.compose_override(["PROPULSE_DB_KEY"])


def test_compose_env_only_takes_endpoint_key_variables() -> None:
    with pytest.raises(ValueError, match="PROPULSE_LLM_KEY_"):
        launcher.compose_env(
            BASE_ENV,
            db_key="0" * 64,
            token="t",
            port=1,
            host_data_dir=Path("/x"),
            llm_keys={"OTHER": "v"},
        )


def test_run_compose_pipes_the_override_and_closes_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class Pipe:
        def __init__(self) -> None:
            self.data = b""
            self.closed = False

        def write(self, data: bytes) -> int:
            self.data += data
            return len(data)

        def close(self) -> None:
            self.closed = True

    class FakePopen:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:  # noqa: ANN401
            captured.update(kwargs)
            self.stdin = Pipe()
            captured["pipe"] = self.stdin

        def __enter__(self) -> "FakePopen":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def wait(self) -> int:
            return 0

    monkeypatch.setattr(launcher.subprocess, "Popen", FakePopen)

    assert launcher.run_compose(["docker"], {}, stdin="services: {}\n") == 0

    assert captured["stdin"] is launcher.subprocess.PIPE
    assert captured["pipe"].data == b"services: {}\n"
    assert captured["pipe"].closed


@pytest.mark.parametrize("breaks", ["write", "close"])
def test_a_broken_override_pipe_names_the_docker_remedy_and_waits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], breaks: str
) -> None:
    waited: list[bool] = []

    class BrokenPipe:
        def write(self, data: bytes) -> int:
            if breaks == "write":
                raise BrokenPipeError
            return len(data)

        def close(self) -> None:
            if breaks == "close":
                raise BrokenPipeError

    class FakePopen:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:  # noqa: ANN401
            self.stdin = BrokenPipe()

        def __enter__(self) -> "FakePopen":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def wait(self) -> int:
            waited.append(True)
            return 0

    monkeypatch.setattr(launcher.subprocess, "Popen", FakePopen)

    assert launcher.run_compose(["docker"], {}, stdin="x") == launcher.EXIT_FAILURE

    assert waited == [True]
    err = capsys.readouterr().err
    assert "did not read the provider key names on its stdin" in err
    assert "Remedy: start Docker Desktop" in err


def test_compose_down_runs_once_compose_exits_with_the_same_environment(
    memory_keyring: MemoryKeyring, compose_down: DownRecorder, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = RecordingRunner(exit_code=17)

    assert _start(runner) == 17

    [(_, up_env)] = runner.calls
    [(argv, env)] = compose_down.calls
    assert type(argv) is list
    assert argv == ["docker", "compose", "down"]
    assert env == up_env
    assert memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] not in capsys.readouterr().err


@pytest.mark.parametrize("failure", [5, FileNotFoundError("docker"), KeyboardInterrupt()], ids=repr)
def test_a_failing_compose_down_is_named_and_keeps_the_exit_code(
    memory_keyring: MemoryKeyring,
    capsys: pytest.CaptureFixture[str],
    failure: int | BaseException,
) -> None:
    def stopper(argv: list[str], env: dict[str, str]) -> int:
        if isinstance(failure, BaseException):
            raise failure
        return failure

    code = launcher.start(runner=RecordingRunner(exit_code=0), stopper=stopper, base_env=BASE_ENV)

    assert code == 0
    err = capsys.readouterr().err
    assert "could not remove the stopped container" in err
    assert "Remedy: delete the stopped propulse container in Docker Desktop" in err
    assert memory_keyring.items[(SERVICE, DB_KEY_ACCOUNT)] not in err
    assert err.rstrip().endswith("propulse companion: stopped")


def test_compose_down_never_runs_when_compose_never_started(
    memory_keyring: MemoryKeyring, compose_down: DownRecorder
) -> None:
    assert _start(RaisingRunner(FileNotFoundError("docker"))) == launcher.EXIT_FAILURE

    assert compose_down.calls == []


def test_a_database_that_cannot_be_seen_refuses_and_never_mints_a_key(
    memory_keyring: MemoryKeyring,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real_stat = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:  # noqa: ANN401
        if Path(path).name == DB_FILE_NAME:
            raise PermissionError("the drive is not ready")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(launcher.os, "stat", stat)
    runner = RecordingRunner()

    code = launcher.start(
        runner=runner, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: str(tmp_path / "data")}
    )

    assert code == launcher.EXIT_FAILURE
    assert runner.calls == []
    assert memory_keyring.writes == 0
    err = capsys.readouterr().err
    assert "the ProPulse data directory is not usable (PermissionError)" in err
    assert launcher.HOST_DATA_DIR_VAR in err
    assert "companion protocol" not in err


def test_a_nul_byte_in_the_override_names_the_data_directory_remedy(
    memory_keyring: MemoryKeyring, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = RecordingRunner()

    code = launcher.start(runner=runner, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: "a\0b"})

    assert code == launcher.EXIT_FAILURE
    assert runner.calls == []
    assert memory_keyring.writes == 0
    err = capsys.readouterr().err
    assert "the ProPulse data directory is not usable" in err
    assert "Traceback" not in err


def test_an_unresolvable_home_names_the_data_directory_remedy(
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unresolvable(env: object) -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(launcher, "resolve_host_data_dir", unresolvable)
    runner = RecordingRunner()

    assert _start(runner) == launcher.EXIT_FAILURE

    assert runner.calls == []
    assert memory_keyring.writes == 0
    assert "the ProPulse data directory is not usable (RuntimeError)" in capsys.readouterr().err


def test_error_mode_mints_no_token_and_starts_no_protocol_server(
    memory_keyring: MemoryKeyring,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_server(token: str, operations: object) -> None:
        raise AssertionError("error mode must not start the companion protocol server")

    monkeypatch.setattr(launcher, "CompanionServer", no_server)
    runner = RecordingRunner(exit_code=0)
    inherited = {**BASE_ENV, launcher.TOKEN_VAR: "old", launcher.URL_VAR: "http://old:1"}

    code = launcher.start(runner=runner, backend_factory=fail.Keyring, base_env=inherited)

    assert code == launcher.EXIT_FAILURE
    _assert_error_mode(runner, "unsafe_backend")
    assert "propulse companion: no protocol; starting Compose" in capsys.readouterr().err


# --------------------------------------------------------------------------- the form driver


@pytest.mark.parametrize(
    ("env", "platform", "channel"),
    [
        ({}, "win32", "msedge"),
        ({}, "darwin", "chrome"),
        ({}, "linux", "chrome"),
        ({launcher.BROWSER_CHANNEL_VAR: "chrome"}, "win32", "chrome"),
        ({launcher.BROWSER_CHANNEL_VAR: " msedge "}, "darwin", "msedge"),
        ({launcher.BROWSER_CHANNEL_VAR: ""}, "win32", "msedge"),
        ({launcher.BROWSER_CHANNEL_VAR: "chromium"}, "win32", None),
        ({launcher.BROWSER_CHANNEL_VAR: "firefox"}, "darwin", None),
    ],
)
def test_the_browser_channel_is_the_setting_or_the_platform_default(
    env: dict[str, str], platform: str, channel: str | None
) -> None:
    assert launcher.browser_channel(env, platform) == channel


class DriverProbe:
    """Stands in for Compose: posts one driver operation through the live protocol."""

    def __init__(self, operation: str, body: dict[str, object]) -> None:
        self.operation = operation
        self.body = body
        self.answers: list[dict[str, Any]] = []

    def __call__(self, argv: list[str], env: dict[str, str]) -> int:
        match = URL.fullmatch(env[launcher.URL_VAR])
        assert match is not None
        payload = json.dumps(self.body).encode()
        connection = http.client.HTTPConnection(LOOPBACK, int(match.group(1)), timeout=10)
        try:
            connection.request(
                "POST",
                f"/ops/{self.operation}",
                body=payload,
                headers={
                    "Authorization": f"Bearer {env[launcher.TOKEN_VAR]}",
                    "Content-Type": "application/json",
                },
            )
            self.answers.append(json.loads(connection.getresponse().read()))
        finally:
            connection.close()
        return 0


class CountingFactory:
    def __init__(self, launcher_seam: Any = None) -> None:  # noqa: ANN401
        self.channels: list[str] = []
        self.seam = launcher_seam

    def __call__(self, channel: str) -> Any:  # noqa: ANN401
        self.channels.append(channel)
        return self.seam if self.seam is not None else _never_launch


def _never_launch() -> Any:  # noqa: ANN401
    raise AssertionError("a refused URL must never launch a browser")


def test_the_default_host_policy_is_the_employer_ats_allowlist() -> None:
    default = inspect.signature(launcher.start).parameters["host_policy"].default

    assert default is EMPLOYER_ATS
    assert default is not REFUSE_ALL


@pytest.mark.parametrize("operation", ["read_form", "fill_form"])
@pytest.mark.parametrize(
    ("url", "status", "refused_as"),
    [
        ("https://www.linkedin.com/jobs/view/4000000001", "job_board_refused", "linkedin.com"),
        ("https://fr.indeed.com/viewjob?jk=1", "job_board_refused", "indeed.com"),
        (
            "https://www.welcometothejungle.com/fr/companies/acme/jobs/x",
            "job_board_refused",
            "welcometothejungle.com",
        ),
        ("https://careers.example.com/jobs/1", "host_refused", None),
        ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", "host_refused", None),
    ],
)
def test_start_refuses_job_boards_by_name_and_other_hosts_without_a_window(
    operation: str, url: str, status: str, refused_as: str | None
) -> None:
    probe = DriverProbe(operation, {"url": url})
    factory = CountingFactory()

    code = launcher.start(
        runner=probe,
        base_env={**BASE_ENV, launcher.BROWSER_CHANNEL_VAR: "chrome"},
        launcher_factory=factory,
    )

    assert code == 0
    [answer] = probe.answers
    assert answer["data"]["status"] == status  # _never_launch would have made it unavailable
    assert answer["data"]["refused_as"] == refused_as
    assert factory.channels == ["chrome"]


def test_start_drives_an_employer_ats_form_host_by_default() -> None:
    base = "https://boards.greenhouse.io/acme"
    fake = FakeLauncher(lambda: FakePage(fixture_pages(base)))
    probe = DriverProbe("read_form", {"url": f"{base}/single_field.html"})

    code = launcher.start(runner=probe, base_env=BASE_ENV, launcher_factory=CountingFactory(fake))

    assert code == 0
    assert probe.answers[0]["data"]["status"] == "ok"
    assert len(fake.browsers) == 1


def test_the_browser_channel_never_reaches_the_container() -> None:
    runner = RecordingRunner()

    launcher.start(runner=runner, base_env={**BASE_ENV, launcher.BROWSER_CHANNEL_VAR: "chrome"})

    compose = (launcher.PROJECT_ROOT / launcher.COMPOSE_FILE).read_text(encoding="utf-8")
    assert launcher.BROWSER_CHANNEL_VAR not in compose


PUBLIC_BASE = "https://jobs.example.com"


def admit_public_fixture(scheme: str, host: str, port: int | None) -> bool:
    """A test policy for a public-looking fixture host, which the production floor admits."""
    return (scheme, host) == ("https", "jobs.example.com")


def test_an_unsupported_channel_names_its_own_remedy_and_leaves_the_driver_unavailable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    probe = DriverProbe("read_form", {"url": f"{PUBLIC_BASE}/single_field.html"})

    code = launcher.start(
        runner=probe,
        base_env={**BASE_ENV, launcher.BROWSER_CHANNEL_VAR: "chromium"},
        host_policy=admit_public_fixture,
    )

    assert code == 0
    answer = probe.answers[0]["data"]
    assert answer["status"] == "driver_unavailable"
    assert answer["remedy"] == CHANNEL_REMEDY
    err = capsys.readouterr().err
    assert launcher.BROWSER_CHANNEL_VAR in err
    assert CHANNEL_REMEDY in err


def test_the_production_floor_holds_whatever_policy_start_is_given() -> None:
    probe = DriverProbe("read_form", {"url": "http://127.0.0.1:9/form.html"})
    factory = CountingFactory()

    launcher.start(
        runner=probe, base_env=BASE_ENV, host_policy=admit_loopback, launcher_factory=factory
    )

    assert probe.answers[0]["data"]["status"] == "host_refused"  # no window was launched


def test_the_upload_root_is_the_export_adapters_offers_folder(tmp_path: Path) -> None:
    assert launcher.UPLOAD_DIR_NAME == OFFERS_DIR
    assert launcher.upload_root(tmp_path) == tmp_path / OFFERS_DIR


def test_stopping_the_companion_closes_a_handed_over_window_says_so_and_waits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeLauncher(lambda: FakePage(fixture_pages(PUBLIC_BASE)))
    probe = DriverProbe("fill_form", {"url": f"{PUBLIC_BASE}/single_field.html"})

    code = launcher.start(
        runner=probe,
        base_env=BASE_ENV,
        host_policy=admit_public_fixture,
        launcher_factory=CountingFactory(fake),
    )

    assert code == 0
    assert probe.answers[0]["data"]["status"] == "ok"
    [browser] = fake.browsers
    assert browser.closed.is_set()  # start returned only after the stop closed the window
    assert HANDED_OVER_CLOSING in capsys.readouterr().err
