"""``companion criteria``: pass ``propulse.main criteria`` through to the running container."""

import pytest

from companion import __main__ as cli
from companion import launcher

BASE_ENV = {"PATH": "/usr/bin", launcher.DB_KEY_VAR: "ab" * 32, launcher.TOKEN_VAR: "a-token"}
CRITERIA_ARGV = [
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main", "criteria"),
]


class Recorder:
    def __init__(self, running: str = "4f2a9c1d\n") -> None:
        self.running = running
        self.runs: list[tuple[list[str], dict[str, str]]] = []

    def probe(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        return 0, self.running

    def run(self, argv: list[str], env: dict[str, str]) -> int:
        self.runs.append((argv, env))
        return 2


def test_criteria_execs_in_the_container_with_its_arguments_verbatim() -> None:
    recorder = Recorder()

    code = launcher.criteria(["set"], runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV)

    assert code == 2
    [(argv, env)] = recorder.runs
    assert argv == [*CRITERIA_ARGV, "set"]
    for secret in launcher.SECRET_VARS:
        assert secret not in env


def test_criteria_needs_the_app_running() -> None:
    recorder = Recorder(running="")

    code = launcher.criteria(["show"], runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV)

    assert code == 1
    assert recorder.runs == []


@pytest.mark.parametrize(
    "args", [["criteria", "set"], ["criteria", "show"], ["criteria", "--help"]]
)
def test_the_command_line_passes_criteria_through(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    seen: list[list[str]] = []

    def fake(rest: list[str]) -> int:
        seen.append(rest)
        return 7

    monkeypatch.setattr(launcher, "criteria", fake)
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    assert cli.main(args) == 7
    assert seen == [args[1:]]
