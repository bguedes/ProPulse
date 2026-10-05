"""``companion audit``: exec the query in the running container; no secret in the child env."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from keyring_double import MemoryKeyring

from companion import __main__ as cli
from companion import launcher

BASE_ENV = {
    "PATH": "/usr/bin",
    "UNRELATED": "kept",
    launcher.DB_KEY_VAR: "ab" * 32,
    launcher.TOKEN_VAR: "a-token",
    launcher.URL_VAR: "http://host.docker.internal:1234",
}
EXEC_PREFIX = [
    "docker",
    "compose",
    "exec",
    "-T",
    "propulse",
    "python",
    "-m",
    "propulse.main",
    "audit",
]
PS_ARGV = ["docker", "compose", "ps", "--status", "running", "-q", "propulse"]
NOT_RUNNING_LINE = "ProPulse is not running: start it with `uv run python -m companion start`\n"


class Recorder:
    """Stands in for both Compose calls: ``ps`` (the probe) and ``exec`` (the runner)."""

    def __init__(self, ps: tuple[int, str] = (0, "4f2a9c1d\n"), exec_code: int = 0) -> None:
        self.ps = ps
        self.exec_code = exec_code
        self.probes: list[tuple[list[str], dict[str, str]]] = []
        self.runs: list[tuple[list[str], dict[str, str]]] = []

    def probe(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        self.probes.append((argv, env))
        return self.ps

    def run(self, argv: list[str], env: dict[str, str]) -> int:
        self.runs.append((argv, env))
        return self.exec_code


def _audit(recorder: Recorder, *args: str, base_env: dict[str, str] | None = None) -> int:
    return launcher.audit(
        list(args),
        runner=recorder.run,
        probe=recorder.probe,
        base_env=BASE_ENV if base_env is None else base_env,
    )


def test_running_app_gets_the_args_verbatim_and_its_exit_code_comes_back(
    default_host_data_dir: Path,
) -> None:
    recorder = Recorder(exec_code=3)

    assert _audit(recorder, "--component", "scorer") == 3

    [(ps_argv, _)] = recorder.probes
    assert ps_argv == PS_ARGV
    [(argv, env)] = recorder.runs
    assert type(argv) is list
    assert argv == [*EXEC_PREFIX, "--component", "scorer"]
    assert env[launcher.HOST_DATA_DIR_VAR] == str(default_host_data_dir)
    assert env["UNRELATED"] == "kept"


def test_the_child_env_carries_no_key_token_or_url() -> None:
    recorder = Recorder()

    _audit(recorder, "--json")

    for _, env in (*recorder.probes, *recorder.runs):
        assert launcher.DB_KEY_VAR not in env
        assert launcher.TOKEN_VAR not in env
        assert launcher.URL_VAR not in env
        assert "ab" * 32 not in env.values()
        assert "a-token" not in env.values()


def test_the_host_data_dir_override_is_passed_through(tmp_path: Path) -> None:
    recorder = Recorder()
    override = tmp_path / "data"

    _audit(recorder, base_env={**BASE_ENV, launcher.HOST_DATA_DIR_VAR: str(override)})

    [(_, env)] = recorder.runs
    assert env[launcher.HOST_DATA_DIR_VAR] == str(override.resolve())
    assert not override.exists()  # audit never creates the data directory


@pytest.mark.parametrize(
    "args",
    [
        ("--since", "2026-09-01", "--until", "2026-09-23T10:00:00+02:00"),
        ("--offer", "a b; echo injected"),
        ("--help",),
        (),
    ],
    ids=["dates", "shell-metacharacters", "help", "none"],
)
def test_arguments_pass_through_unchanged(args: tuple[str, ...]) -> None:
    recorder = Recorder()

    _audit(recorder, *args)

    [(argv, _)] = recorder.runs
    assert argv == [*EXEC_PREFIX, *args]


@pytest.mark.parametrize("ps", [(0, ""), (0, "  \n")], ids=["empty", "blank"])
def test_not_running_prints_the_remedy_and_never_execs(
    capsys: pytest.CaptureFixture[str], ps: tuple[int, str]
) -> None:
    recorder = Recorder(ps=ps)

    assert _audit(recorder, "--json") == launcher.EXIT_FAILURE

    assert recorder.runs == []
    captured = capsys.readouterr()
    assert captured.err == NOT_RUNNING_LINE
    assert captured.out == ""


def test_base_env_is_not_modified() -> None:
    base = dict(BASE_ENV)

    _audit(Recorder(), base_env=base)

    assert base == BASE_ENV


class RaisingProbe:
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def __call__(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        raise self.error


@pytest.mark.parametrize(
    ("error", "code", "expected"),
    [
        (FileNotFoundError("docker"), launcher.EXIT_FAILURE, "Docker Desktop"),
        (PermissionError("denied"), launcher.EXIT_FAILURE, "PermissionError"),
        (KeyboardInterrupt(), launcher.EXIT_INTERRUPTED, ""),
    ],
    ids=["no-docker", "os-error", "ctrl-c"],
)
def test_docker_failures_name_a_remedy(
    capsys: pytest.CaptureFixture[str], error: BaseException, code: int, expected: str
) -> None:
    recorder = Recorder()

    assert launcher.audit([], runner=recorder.run, probe=RaisingProbe(error), base_env={}) == code

    assert recorder.runs == []
    err = capsys.readouterr().err
    assert expected in err
    assert "Traceback" not in err


def test_audit_never_touches_the_keychain(memory_keyring: MemoryKeyring) -> None:
    _audit(Recorder())

    assert memory_keyring.items == {}
    assert memory_keyring.writes == 0


def test_audit_writes_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    _audit(Recorder())

    assert list(tmp_path.iterdir()) == []


def test_capture_compose_returns_the_code_and_stdout_without_a_shell() -> None:
    probe = "import sys; sys.stdout.write(sys.argv[1]); sys.exit(4)"

    code, out = launcher.capture_compose(
        [sys.executable, "-c", probe, "a b; echo injected"], dict(os.environ)
    )

    assert (code, out) == (4, "a b; echo injected")


# --------------------------------------------------------------------------- the command line


def test_cli_audit_passes_everything_after_it_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []

    def fake_audit(args: list[str]) -> int:
        received.append(args)
        return 7

    monkeypatch.setattr(launcher, "audit", fake_audit)

    assert cli.main(["audit", "--component", "scorer", "--json"]) == 7
    assert received == [["--component", "scorer", "--json"]]


def test_cli_start_still_dispatches_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "start", lambda **_: 5)
    monkeypatch.setattr(launcher, "audit", lambda args: pytest.fail("audit must not run"))

    assert cli.main(["start"]) == 5


def test_cli_lists_audit_in_its_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])

    assert raised.value.code == 0
    assert "audit" in capsys.readouterr().out


def test_cli_rejects_an_unknown_command() -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["nope"])

    assert raised.value.code == 2


@pytest.mark.parametrize("ps", [(1, ""), (14, "4f2a9c1d\n")], ids=["docker-stopped", "bad-file"])
def test_a_failing_ps_names_a_docker_remedy_not_not_running(
    capsys: pytest.CaptureFixture[str], ps: tuple[int, str]
) -> None:
    recorder = Recorder(ps=ps)

    assert _audit(recorder) == launcher.EXIT_FAILURE

    assert recorder.runs == []
    err = capsys.readouterr().err
    assert f"Docker Compose could not run (exit code {ps[0]})" in err
    assert "Remedy: start Docker Desktop" in err
    assert "not running" not in err


def test_a_ps_that_times_out_names_a_docker_remedy(capsys: pytest.CaptureFixture[str]) -> None:
    timeout = subprocess.TimeoutExpired(PS_ARGV, launcher.PROBE_TIMEOUT_SECONDS)
    recorder = Recorder()

    code = launcher.audit([], runner=recorder.run, probe=RaisingProbe(timeout), base_env={})

    assert code == launcher.EXIT_FAILURE
    assert recorder.runs == []
    err = capsys.readouterr().err
    assert f"did not answer within {launcher.PROBE_TIMEOUT_SECONDS} seconds" in err
    assert "Remedy: start Docker Desktop" in err


def test_capture_compose_is_bounded_by_the_probe_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "PROBE_TIMEOUT_SECONDS", 0.5)

    with pytest.raises(subprocess.TimeoutExpired):
        launcher.capture_compose(
            [sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ)
        )


@pytest.mark.parametrize(
    "error", [RuntimeError("no home directory"), OSError("unreadable")], ids=["runtime", "os"]
)
def test_an_unresolvable_data_dir_names_a_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    def broken(env: object) -> Path:
        raise error

    monkeypatch.setattr(launcher, "resolve_host_data_dir", broken)
    recorder = Recorder()

    assert _audit(recorder) == launcher.EXIT_FAILURE

    assert recorder.probes == []
    err = capsys.readouterr().err
    assert f"could not be resolved ({type(error).__name__})" in err
    assert "Remedy:" in err
    assert "Traceback" not in err


def test_cli_audit_after_a_double_dash_is_still_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []

    def fake_audit(args: list[str]) -> int:
        received.append(args)
        return 0

    monkeypatch.setattr(launcher, "audit", fake_audit)
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    assert cli.main(["--", "audit", "--json"]) == 0
    assert received == [["--json"]]


@pytest.mark.parametrize("command", ["audit", "start", "key"])
def test_cli_rejects_an_option_before_the_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    monkeypatch.setattr(launcher, "audit", lambda args: pytest.fail("audit must not run"))
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    with pytest.raises(SystemExit) as raised:
        cli.main(["--foo", command, "--json"])

    assert raised.value.code == 2
    assert "unrecognized arguments: --foo" in capsys.readouterr().err


def test_cli_start_rejects_extra_arguments() -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["start", "--json"])

    assert raised.value.code == 2


def test_cli_reads_sys_argv_for_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    received: list[list[str]] = []

    def fake_audit(args: list[str]) -> int:
        received.append(args)
        return 4

    monkeypatch.setattr(launcher, "audit", fake_audit)
    monkeypatch.setattr(sys, "argv", ["companion", "audit", "--json"])

    assert cli.main() == 4
    assert received == [["--json"]]


def test_cli_reads_sys_argv_for_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "start", lambda **_: 6)
    monkeypatch.setattr(launcher, "audit", lambda args: pytest.fail("audit must not run"))
    monkeypatch.setattr(sys, "argv", ["companion", "start"])

    assert cli.main() == 6
