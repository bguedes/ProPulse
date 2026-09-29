"""``help [COMMAND [ACTION]]``: every command's help, on the host, with or without the app.

The pass-through commands' help comes from the container's own parser
(:func:`propulse.api.cli.build_parser`), built here under the companion's program name, so the
help printed on the host is the one the container would print. ``start`` and ``key`` are the
companion's own. Nothing here starts Docker or reads the keychain.
"""

import argparse
from collections.abc import Callable, Sequence
from typing import Final

from companion import console
from propulse.api.cli_help import HOST_COMMAND

PROG: Final = HOST_COMMAND
HELP_COMMAND: Final = "help"
KEY: Final = "key"
MAX_TOPIC_WORDS: Final = 2
TOO_MANY_WORDS: Final = (
    "propulse companion: help takes a command and at most one action, for example "
    "`help offer adapt`"
)
NO_ACTIONS: Final = "propulse companion: `{command}` has no actions: run `help {command}`"

type ParserFactory = Callable[[], argparse.ArgumentParser]


def _printed(parser: argparse.ArgumentParser, argv: Sequence[str]) -> int | None:
    """Parse ``argv``; the exit code when argparse printed a help or a usage error, else None."""
    try:
        parser.parse_args(list(argv))
    except SystemExit as stop:  # argparse prints the help (0) or the usage error (2), then exits
        return stop.code if isinstance(stop.code, int) else 0
    return None


def container_parser() -> argparse.ArgumentParser:
    """The container's command line, named as the companion's.

    Imported on first use, so ``start`` and ``key`` never pay for it; help and every
    pass-through command do (about half a second), since their arguments are parsed on the host.
    """
    from propulse.api.cli import build_parser  # noqa: PLC0415 - start and key skip the import

    return build_parser(prog=PROG)


def checked_on_host(argv: Sequence[str], parser: ParserFactory = container_parser) -> int | None:
    """Parse a pass-through command's ``argv`` (``[command, *rest]``) on the host first.

    A ``--help`` or a usage error is printed here, app running or not.

    Returns:
        The exit code once a help or a usage error is printed; ``None`` when the arguments
        are valid, so the command runs in the container, which parses them again.
    """
    return _printed(parser(), argv)


def _subparser(parser: argparse.ArgumentParser, name: str) -> argparse.ArgumentParser | None:
    """The sub-command ``name`` of ``parser``, or ``None``."""
    for action in parser._actions:  # argparse exposes its sub-commands only there
        if isinstance(action, argparse._SubParsersAction):
            found: argparse.ArgumentParser | None = action.choices.get(name)
            return found
    return None


def _takes_actions(parser: argparse.ArgumentParser) -> bool:
    return any(isinstance(action, argparse._SubParsersAction) for action in parser._actions)


def show(
    topic: Sequence[str],
    *,
    top: argparse.ArgumentParser,
    key: ParserFactory,
    pass_through: frozenset[str],
    parser: ParserFactory = container_parser,
) -> int:
    """Print the help of ``topic``: nothing (every command), a command, or a command's action.

    Args:
        topic: The words after ``help``.
        top: The companion's own parser.
        key: Builds the ``key`` command's parser.
        pass_through: The commands the container runs.
        parser: Builds the container's parser.

    Returns:
        0 once a help is printed; 2 for an unknown command or action, or too many words.
    """
    words = list(topic)
    if not words or words == [HELP_COMMAND]:
        top.print_help()
        return 0
    if len(words) > MAX_TOPIC_WORDS:
        console.say(TOO_MANY_WORDS)
        return 2
    command, actions = words[0], words[1:]
    if command == KEY:
        code = _printed(key(), [*actions, "--help"])
        return 0 if code is None else code
    owner = parser() if command in pass_through else top
    sub = _subparser(owner, command)
    if actions and sub is not None and not _takes_actions(sub):
        console.say(NO_ACTIONS.format(command=command))
        return 2
    if command in pass_through:
        code = _printed(owner, [command, *actions, "--help"])
    else:  # start, or an unknown command: the companion's parser prints the help or the error
        code = _printed(top, [command, *actions, "--help"])
    return 0 if code is None else code
