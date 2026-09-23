"""``companion gate``: exec the gate report in the running container, through the audit path."""

import pytest

from companion import __main__ as cli
from companion import launcher

BASE_ENV = {
    "PATH": "/usr/bin",
    "UNRELATED": "kept",
    launcher.DB_KEY_VAR: "ab" * 32,
    launcher.TOKEN_VAR: "a-token",
    launcher.URL_VAR: "http://host.docker.internal:1234",
}
GATE_ARGV = [
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main", "gate"),
]
PS_ARGV = ["docker", "compose", "ps", "--status", "running", "-q", "propulse"]


class Recorder:
    """Stands in for both Compose calls: ``ps`` (the probe) and ``exec`` (the runner)."""

    def __init__(self, ps: tuple[int, str] = (0, "4f2a9c1d\n"), exec_code: int = 1) -> None:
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


def _gate(recorder: Recorder, *args: str) -> int:
    return launcher.gate(list(args), runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV)


def test_gate_execs_in_the_running_container_and_returns_its_code() -> None:
    recorder = Recorder(exec_code=1)

    assert _gate(recorder) == 1

    [(ps_argv, _)] = recorder.probes
    assert ps_argv == PS_ARGV
    [(argv, env)] = recorder.runs
    assert argv == GATE_ARGV == [*launcher.EXEC_ARGV, launcher.GATE_COMMAND]
    for secret in launcher.SECRET_VARS:
        assert secret not in env
    assert env["UNRELATED"] == "kept"
    assert launcher.HOST_DATA_DIR_VAR in env


def test_gate_passes_its_arguments_verbatim() -> None:
    recorder = Recorder(exec_code=0)

    assert _gate(recorder, "--help") == 0

    [(argv, _)] = recorder.runs
    assert argv == [*GATE_ARGV, "--help"]


def test_gate_when_not_running_names_the_start_command(capsys: pytest.CaptureFixture[str]) -> None:
    recorder = Recorder(ps=(0, ""))

    assert _gate(recorder) == launcher.EXIT_FAILURE

    assert recorder.runs == []
    assert capsys.readouterr().err == f"{launcher.NOT_RUNNING}\n"


def test_gate_when_docker_fails_names_a_remedy(capsys: pytest.CaptureFixture[str]) -> None:
    recorder = Recorder(ps=(1, ""))

    assert _gate(recorder) == launcher.EXIT_FAILURE

    assert recorder.runs == []
    assert "Remedy:" in capsys.readouterr().err


def test_gate_without_docker_names_a_remedy(capsys: pytest.CaptureFixture[str]) -> None:
    def missing(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        raise FileNotFoundError("docker")

    code = launcher.gate([], runner=Recorder().run, probe=missing, base_env=BASE_ENV)

    assert code == launcher.EXIT_FAILURE
    assert "Docker Desktop" in capsys.readouterr().err


def test_cli_gate_dispatches_with_the_rest_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_gate(args: list[str]) -> int:
        seen.append(list(args))
        return 3

    monkeypatch.setattr(launcher, "gate", fake_gate)
    monkeypatch.setattr(launcher, "audit", lambda args: pytest.fail("audit must not run"))
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    assert cli.main(["gate", "--json", "x"]) == 3
    assert seen == [["--json", "x"]]


def test_cli_audit_still_dispatches_to_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launcher, "audit", lambda args: 7)
    monkeypatch.setattr(launcher, "gate", lambda args: pytest.fail("gate must not run"))

    assert cli.main(["audit"]) == 7
