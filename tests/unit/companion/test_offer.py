"""``companion offer``: pass ``propulse.main offer`` through to the running container."""

import pytest

from companion import __main__ as cli
from companion import launcher

BASE_ENV = {"PATH": "/usr/bin", launcher.DB_KEY_VAR: "ab" * 32, launcher.TOKEN_VAR: "a-token"}
OFFER_ARGV = [
    *("docker", "compose", "exec", "-T", "propulse"),
    *("python", "-m", "propulse.main", "offer"),
]
ADD = ["add", "--url", "https://example.com/1", "--title", "T", "--company", "C"]


class Recorder:
    def __init__(self, running: str = "4f2a9c1d\n") -> None:
        self.running = running
        self.runs: list[tuple[list[str], dict[str, str]]] = []

    def probe(self, argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        return 0, self.running

    def run(self, argv: list[str], env: dict[str, str]) -> int:
        self.runs.append((argv, env))
        return 2


def test_offer_execs_in_the_container_with_its_arguments_verbatim() -> None:
    recorder = Recorder()

    code = launcher.offer(ADD, runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV)

    assert code == 2  # the container's own exit code comes back
    [(argv, env)] = recorder.runs
    assert argv == [*OFFER_ARGV, *ADD]
    for secret in launcher.SECRET_VARS:
        assert secret not in env


def test_offer_needs_the_app_running() -> None:
    recorder = Recorder(running="")

    code = launcher.offer(["list"], runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV)

    assert code == 1
    assert recorder.runs == []


@pytest.mark.parametrize("args", [["offer", *ADD], ["offer", "show", "3"], ["offer", "list"]])
def test_the_command_line_passes_offer_through(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    seen: list[list[str]] = []

    def fake_offer(rest: list[str]) -> int:
        seen.append(rest)
        return 7

    monkeypatch.setattr(launcher, "offer", fake_offer)
    monkeypatch.setattr(launcher, "start", lambda: pytest.fail("start must not run"))

    assert cli.main(args) == 7
    assert seen == [args[1:]]


@pytest.mark.parametrize(
    ("args", "tty", "hinted"),
    [
        (ADD, True, True),
        (ADD, False, False),
        (["hydrate", "3"], True, True),
        (["hydrate", "3", "--apply-url", "https://e.com/1"], False, False),
        (["list"], True, False),
        (["show", "1"], True, False),
    ],
)
def test_offer_add_on_a_terminal_says_how_to_end_the_text(
    capsys: pytest.CaptureFixture[str], args: list[str], tty: bool, hinted: bool
) -> None:
    recorder = Recorder()

    launcher.offer(
        args, runner=recorder.run, probe=recorder.probe, base_env=BASE_ENV, is_tty=lambda: tty
    )

    err = capsys.readouterr().err
    assert (launcher.OFFER_PASTE_HINT in err) is hinted
    assert len(recorder.runs) == 1
    if hinted:
        assert err.splitlines() == [launcher.OFFER_PASTE_HINT]
        assert "Ctrl-Z then Enter" in err and "Ctrl-D" in err


def test_the_default_tty_check_survives_a_missing_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", None)

    assert launcher._stdin_is_tty() is False


@pytest.mark.parametrize(
    "args",
    [
        ["hydrate", "3", "--apply-url", "https://jobs.lever.co/acme/1"],
        ["hydrate", "3", "--apply-url=https://jobs.lever.co/acme/1"],
    ],
)
def test_a_url_alone_on_a_terminal_gets_an_empty_stdin_and_no_hint(
    capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    recorder, blank = Recorder(), Recorder()

    launcher.offer(
        args,
        runner=recorder.run,
        probe=recorder.probe,
        base_env=BASE_ENV,
        is_tty=lambda: True,
        blank_runner=blank.run,
    )

    assert launcher.OFFER_PASTE_HINT not in capsys.readouterr().err
    assert (len(recorder.runs), len(blank.runs)) == (0, 1)
    assert blank.runs[0][0][-len(args) :] == args


def test_a_url_alone_off_a_terminal_still_reads_the_redirected_stdin() -> None:
    recorder, blank = Recorder(), Recorder()
    args = ["hydrate", "3", "--apply-url", "https://jobs.lever.co/acme/1"]

    launcher.offer(
        args,
        runner=recorder.run,
        probe=recorder.probe,
        base_env=BASE_ENV,
        is_tty=lambda: False,
        blank_runner=blank.run,
    )

    assert (len(recorder.runs), len(blank.runs)) == (1, 0)


def test_the_blank_runner_feeds_an_empty_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def fake_run(argv: list[str], env: dict[str, str], *, stdin: str | None = None) -> int:
        seen.append(stdin)
        return 0

    monkeypatch.setattr(launcher, "run_compose", fake_run)

    assert launcher.run_compose_without_stdin(["docker"], {}) == 0
    assert seen == [""]
