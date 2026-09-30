"""Shared fakes for the companion's Compose commands: the environment, ``ps``, a recorder."""

from companion import launcher

BASE_ENV = {
    "PATH": "/usr/bin",
    "UNRELATED": "kept",
    launcher.DB_KEY_VAR: "ab" * 32,
    launcher.TOKEN_VAR: "a-token",
    launcher.URL_VAR: "http://host.docker.internal:1234",
}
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


class DownRecorder:
    """Stands in for ``docker compose down``: records each call and returns ``exit_code``."""

    def __init__(self) -> None:
        self.exit_code = 0
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv: list[str], env: dict[str, str]) -> int:
        self.calls.append((argv, env))
        return self.exit_code
