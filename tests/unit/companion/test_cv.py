"""``companion cv``: pass ``propulse.main cv`` through to the running container, stdin attached."""

import subprocess
from typing import Any

import pytest

from companion import __main__ as cli
from companion import launcher

BASE_ENV = {"PATH": "/usr/bin", launcher.DB_KEY_VAR: "ab" * 32, launcher.TOKEN_VAR: "a-token"}
CV_ARGV = [
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main", "cv"),
]


class Recorder:
    def __init__(self) -> None:
        self.runs: list[tuple[list[str], dict[str, str]]] = []

    def probe(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        return 0, "4f2a9c1d\n"

    def run(self, argv: list[str], env: dict[str, str]) -> int:
        self.runs.append((argv, env))
        return 0


def test_cv_execs_in_the_container_with_its_arguments_verbatim() -> None:
    recorder = Recorder()

    code = launcher.cv(
        ["import", "--yes"], runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV
    )

    assert code == 0
    [(argv, env)] = recorder.runs
    assert argv == [*CV_ARGV, "import", "--yes"]
    for secret in launcher.SECRET_VARS:
        assert secret not in env


@pytest.mark.parametrize(
    "args", [["cv", "import"], ["cv", "claims"], ["cv", "require", "0123456789abcdef"]]
)
def test_the_command_line_passes_cv_through(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    seen: list[list[str]] = []

    def fake_cv(rest: list[str]) -> int:
        seen.append(rest)
        return 7

    monkeypatch.setattr(launcher, "cv", fake_cv)
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    assert cli.main(args) == 7
    assert seen == [args[1:]]


def test_the_compose_child_inherits_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakePopen:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:  # noqa: ANN401
            captured.update(kwargs)

        def __enter__(self) -> "FakePopen":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def wait(self) -> int:
            return 0

    monkeypatch.setattr(subprocess, "Popen", FakePopen)

    assert launcher.run_compose(["docker", "compose", "exec"], {}) == 0
    assert "stdin" not in captured  # inherited, so `cv import` can ask before saving
    assert "-i" not in launcher.EXEC_ARGV and "--interactive=false" not in launcher.EXEC_ARGV
