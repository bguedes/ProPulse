"""``companion help`` and every ``--help``: answered on the host, app running or not."""

import argparse

import pytest

from companion import __main__ as cli
from companion import help_command, launcher
from propulse.api.cli import build_parser
from propulse.api.cli_help import FORMATTER, HOST_COMMAND, examples, powershell_note

PASS_THROUGH = ("audit", "gate", "cost", "cv", "offer", "criteria", "watch")
ACTIONS = {
    "cv": ("import", "claims", "require", "unrequire"),
    "offer": ("add", "hydrate", "show", "list", "score", "adapt"),
    "criteria": ("show", "set"),
    "watch": ("run", "status"),
    "key": ("set", "list"),
}


@pytest.fixture(autouse=True)
def _no_container(monkeypatch: pytest.MonkeyPatch) -> None:
    """Help never reaches Docker: every pass-through handler fails the test."""
    for name in ("audit", "gate", "cost", "cv", "offer", "criteria", "watch", "start"):
        monkeypatch.setattr(launcher, name, lambda *_: pytest.fail("the container must not run"))


def test_help_alone_prints_every_command_and_how_to_start(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["help"]) == 0

    out = capsys.readouterr().out
    for command in ("start", "help", "key", *PASS_THROUGH):
        assert f"\n    {command} " in out
    assert "getting started:" in out
    assert "help COMMAND [ACTION]" in out


def test_help_help_prints_the_same_as_help(capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["help"])
    alone = capsys.readouterr().out

    assert cli.main(["help", "help"]) == 0
    assert capsys.readouterr().out == alone


@pytest.mark.parametrize("command", ["start", "key", *PASS_THROUGH])
def test_help_of_each_command_has_a_description_and_examples(
    capsys: pytest.CaptureFixture[str], command: str
) -> None:
    assert cli.main(["help", command]) == 0

    out = capsys.readouterr().out
    assert out.startswith(f"usage: uv run python -m companion {command}")
    assert f"examples:\n  {HOST_COMMAND} {command}" in out


@pytest.mark.parametrize(
    ("command", "action"),
    [(command, action) for command, actions in ACTIONS.items() for action in actions],
)
def test_help_of_each_action_has_examples(
    capsys: pytest.CaptureFixture[str], command: str, action: str
) -> None:
    assert cli.main(["help", command, action]) == 0

    out = capsys.readouterr().out
    assert out.startswith(f"usage: uv run python -m companion {command} {action}")
    assert f"{HOST_COMMAND} {command} {action}" in out


@pytest.mark.parametrize(
    "argv", [["offer", "adapt", "--help"], ["gate", "-h"], ["audit", "--json", "--help"]]
)
def test_a_pass_through_help_is_printed_on_the_host(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    assert cli.main(argv) == 0

    assert capsys.readouterr().out.startswith(f"usage: uv run python -m companion {argv[0]}")


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["cv"], "the following arguments are required: ACTION"),
        (["offer", "show", "abc"], "expected an Offer number or a UUID"),
        (["offer", "nope"], "invalid choice: 'nope'"),
    ],
)
def test_a_pass_through_usage_error_is_printed_on_the_host(
    capsys: pytest.CaptureFixture[str], argv: list[str], error: str
) -> None:
    assert cli.main(argv) == 2

    assert error in capsys.readouterr().err


@pytest.mark.parametrize(
    ("topic", "error"),
    [
        (["nope"], "invalid choice: 'nope'"),
        (["offer", "nope"], "invalid choice: 'nope'"),
        (["key", "nope"], "invalid choice: 'nope'"),
        (["offer", "adapt", "3"], "at most one action"),
        (["start", "nope"], "`start` has no actions"),
        (["gate", "nope"], "`gate` has no actions"),
    ],
)
def test_help_of_an_unknown_topic_names_the_choices(
    capsys: pytest.CaptureFixture[str], topic: list[str], error: str
) -> None:
    assert cli.main(["help", *topic]) == 2

    assert error in capsys.readouterr().err


def test_valid_arguments_still_run_in_the_container(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_offer(rest: list[str]) -> int:
        seen.append(rest)
        return 7

    monkeypatch.setattr(launcher, "offer", fake_offer)

    assert cli.main(["offer", "adapt", "3", "--force"]) == 7
    assert seen == [["adapt", "3", "--force"]]


def _commands(parser: argparse.ArgumentParser) -> dict[str, str]:
    """Each command's name and its description and examples."""
    [group] = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    return {name: f"{sub.description}|{sub.epilog}" for name, sub in group.choices.items()}


def test_the_host_parser_is_the_containers_under_another_name() -> None:
    host, container = help_command.container_parser(), build_parser()

    assert host.prog == HOST_COMMAND
    assert container.prog == "python -m propulse.main"
    assert _commands(host).keys() == _commands(container).keys()
    assert _commands(host) == _commands(container)


def test_a_description_wraps_and_examples_keep_their_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "80")  # argparse sizes its help from the terminal
    parser = argparse.ArgumentParser(
        prog="p",
        description="word " * 40,
        epilog=examples("offer list", "offer adapt 3"),
        formatter_class=FORMATTER,
    )

    text = parser.format_help()
    assert all(len(line) <= 80 for line in text.split("examples:")[0].splitlines())
    assert f"  {HOST_COMMAND} offer list\n  {HOST_COMMAND} offer adapt 3" in text


def test_stdin_commands_say_how_to_redirect_from_powershell(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for action in ("add", "hydrate"):
        cli.main(["help", "offer", action])
        assert "cmd /c" in " ".join(capsys.readouterr().out.split())
    cli.main(["help", "criteria", "set"])
    assert "cmd /c" in " ".join(capsys.readouterr().out.split())
    assert powershell_note("x").endswith('cmd /c "uv run python -m companion x".')


def test_main_parses_with_the_shared_parser() -> None:
    from propulse import main  # noqa: PLC0415 - heavy; only this test needs it
    from propulse.api import cli  # noqa: PLC0415

    assert main.build_parser is cli.build_parser


def test_an_abbreviated_option_reaches_the_container_as_typed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr(launcher, "audit", lambda rest: seen.append(rest) or 0)

    assert cli.main(["audit", "--comp", "scorer"]) == 0
    assert seen[-1] == ["--comp", "scorer"]
