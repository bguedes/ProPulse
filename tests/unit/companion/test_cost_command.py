"""``companion cost``: exec the cost report in the running container, through the exec path."""

import pytest

from companion import __main__ as cli
from companion import launcher
from tests.unit.companion.test_gate import BASE_ENV, PS_ARGV, Recorder

COST_ARGV = [
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main", "cost"),
]


def test_cost_execs_in_the_running_container_with_its_arguments_verbatim() -> None:
    recorder = Recorder(exec_code=0)

    code = launcher.cost(
        ["--month", "2026-09"], runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV
    )

    assert code == 0
    [(ps_argv, _)] = recorder.probes
    assert ps_argv == PS_ARGV
    [(argv, env)] = recorder.runs
    assert argv == [*COST_ARGV, "--month", "2026-09"]
    assert [*launcher.EXEC_ARGV, launcher.COST_COMMAND] == COST_ARGV
    for secret in launcher.SECRET_VARS:
        assert secret not in env


def test_cost_when_not_running_names_the_start_command(capsys: pytest.CaptureFixture[str]) -> None:
    recorder = Recorder(ps=(0, ""))

    code = launcher.cost([], runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV)

    assert code == launcher.EXIT_FAILURE
    assert recorder.runs == []
    assert capsys.readouterr().err == f"{launcher.NOT_RUNNING}\n"


def test_cli_cost_dispatches_with_the_rest_verbatim(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_cost(args: list[str]) -> int:
        seen.append(list(args))
        return 4

    monkeypatch.setattr(launcher, "cost", fake_cost)
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    assert cli.main(["cost", "--month", "2026-09"]) == 4
    assert seen == [["--month", "2026-09"]]
