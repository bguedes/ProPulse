"""Command line: ``uv run python -m companion <command>``.

The commands: ``start``, ``help``, ``key``, ``audit``, ``gate``, ``cost``, ``cv``, ``offer``,
``criteria`` and ``watch``. Everything after ``audit``, ``gate``, ``cost``, ``cv``, ``offer``,
``criteria`` or ``watch`` is first parsed on the host by the container's own parser (its help
and usage errors are printed there), then handed, verbatim, to the same ``propulse.main`` command
inside the running container, which parses it again; the companion never acts on it.
``key set <endpoint>`` (``key set imap`` for the job-alert mailbox, ``key set langfuse`` for the
tracing keys) and ``key list`` are the
companion's own: they store and list keys in the OS keychain, on the host. ``help`` and every
``--help`` are answered on the host too (see :mod:`companion.help_command`), so they work while
the app is stopped.
"""

import argparse
import sys
from collections.abc import Sequence
from typing import Final

from companion import help_command, key_command, launcher
from companion.app_opener import NO_BROWSER_FLAG, NO_BROWSER_VAR
from propulse.api.cli_help import FORMATTER, examples

AUDIT: Final = launcher.AUDIT_COMMAND
GATE: Final = launcher.GATE_COMMAND
COST: Final = launcher.COST_COMMAND
CV: Final = launcher.CV_COMMAND
OFFER: Final = launcher.OFFER_COMMAND
CRITERIA: Final = launcher.CRITERIA_COMMAND
WATCH: Final = launcher.WATCH_COMMAND
PASSTHROUGH: Final = (AUDIT, GATE, COST, CV, OFFER, CRITERIA, WATCH)
KEY: Final = key_command.KEY_COMMAND
START: Final = "start"


GETTING_STARTED: Final = """getting started:
  uv run python -m companion start              start the app (it keeps this terminal until
                                                Ctrl+C: run the next lines in another one); it
                                                opens http://127.0.0.1:8000 in your browser
                                                once the app answers (--no-browser: it does not)
  uv run python -m companion gate               check the keychain, the local model and the CV
  uv run python -m companion cv import          import your CV from the inbox
  uv run python -m companion criteria set < criteria.toml
  uv run python -m companion key set imap       store the job-alert mailbox's credentials
  uv run python -m companion watch run          read the job-alert mailbox now
  uv run python -m companion offer list         list the Offers worth a look
  uv run python -m companion offer adapt 3      adapt your CV to Offer 3

more help:
  uv run python -m companion help COMMAND [ACTION]   for example: help offer adapt
  uv run python -m companion COMMAND --help          the same, from any command"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=help_command.PROG,
        description=(
            "The ProPulse host companion: it starts the app and runs every command against it. "
            "Nothing it does ever submits an application."
        ),
        epilog=GETTING_STARTED,
        formatter_class=FORMATTER,
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    start = commands.add_parser(
        START,
        help="fetch the key, start the protocol, run Docker Compose, open the app",
        description=(
            "Fetch the store key from the OS keychain, start the host protocol, then run the app "
            "with Docker Compose. Docker Desktop must be running. Stop it with Ctrl+C. "
            f"Once the app answers, {launcher.APP_URL} opens in your default browser, once; "
            f"{NO_BROWSER_FLAG}, or {NO_BROWSER_VAR}=1 in the shell or in .env, skips that; a "
            "browser that cannot open, a text-mode one or a server already on that address "
            "prints the address instead. "
            "The form driver it serves opens a visible browser window and fills a form only; "
            "it has no submit operation."
        ),
        epilog=examples(START, f"{START} {NO_BROWSER_FLAG}"),
        formatter_class=FORMATTER,
    )
    start.add_argument(
        NO_BROWSER_FLAG,
        dest="no_browser",
        action="store_true",
        help="do not open the app in the browser once it answers",
    )
    commands.add_parser(
        help_command.HELP_COMMAND,
        help="print the help of every command, or of one command or action",
        add_help=False,
    )
    commands.add_parser(
        KEY,
        help="store a provider's API key (`key set <endpoint>`), the job-alert mailbox's "
        "credentials (`key set imap`) or the tracing keys (`key set langfuse`) in the OS "
        "keychain, or `key list`",
        add_help=False,
    )
    commands.add_parser(AUDIT, help="query the audit log of the running app", add_help=False)
    commands.add_parser(
        GATE,
        help="print the running app's first-run checks; exit 0 when all pass",
        add_help=False,
    )
    commands.add_parser(
        COST,
        help="print the running app's model spend, cap and per-role breakdown",
        add_help=False,
    )
    commands.add_parser(
        CV, help="import your CV (`cv import`) or manage its claims", add_help=False
    )
    commands.add_parser(
        OFFER,
        help="add, hydrate, list, show, score, adapt, ensemble or unhide Offers",
        add_help=False,
    )
    commands.add_parser(
        CRITERIA,
        help="show the scoring criteria, or set them from a TOML file on stdin",
        add_help=False,
    )
    commands.add_parser(
        WATCH,
        help="read the job-alert mailbox now (`watch run`), or show the Watcher's state "
        "(`watch status`)",
        add_help=False,
    )
    return parser


def _pass_through(command: str, rest: list[str]) -> int:
    """Run ``command`` in the container, once its arguments parse on the host.

    Its help and its usage errors are printed on the host, so they work with the app stopped.
    """
    code = help_command.checked_on_host([command, *rest])
    if code is not None:
        return code
    handlers = {
        AUDIT: launcher.audit,
        GATE: launcher.gate,
        COST: launcher.cost,
        CV: launcher.cv,
        OFFER: launcher.offer,
        CRITERIA: launcher.criteria,
        WATCH: launcher.watch,
    }
    return handlers[command](rest)


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run the chosen command.

    The command is chosen by argparse. For ``audit``, ``gate``, ``cost``, ``cv``, ``offer``,
    ``criteria`` and ``watch``, the arguments are first parsed on the host by the container's
    own parser, so ``--help`` and usage errors work with the app stopped; valid arguments are
    then passed on verbatim, and the container parses them again. ``help [COMMAND [ACTION]]``
    prints any command's help; no command at all prints the companion's help.

    Args:
        argv: The arguments after the program name; ``sys.argv[1:]`` by default.

    Returns:
        The process exit code.
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = _parser()
    parsed, extras = parser.parse_known_args(arguments)
    if parsed.command is None:
        parser.print_help()
        return 0
    position = arguments.index(parsed.command)
    dropped = [argument for argument in arguments[:position] if argument != "--"]
    if dropped:  # the command would never see an option placed before it
        parser.error(f"unrecognized arguments: {' '.join(dropped)}")
    rest = arguments[position + 1 :]
    if parsed.command in PASSTHROUGH:
        return _pass_through(parsed.command, rest)
    if parsed.command == KEY:
        return key_command.key(rest)
    if parsed.command == help_command.HELP_COMMAND:
        return help_command.show(
            rest, top=parser, key=key_command.parser, pass_through=frozenset(PASSTHROUGH)
        )
    if extras:
        parser.error(f"unrecognized arguments: {' '.join(extras)}")
    return launcher.start(open_browser=not parsed.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
