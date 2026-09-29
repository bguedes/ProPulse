"""What every command's help shares: its formatter and its examples.

Help is written for the host command, ``uv run python -m companion``, since that is what Bruno
types; the container runs the same parser under another program name.
"""

import argparse
from typing import Final

HOST_COMMAND: Final = "uv run python -m companion"
EXAMPLES_TITLE: Final = "examples:"
POWERSHELL_STDIN: Final = (
    "PowerShell has no < redirection (and its pipe to a program can mangle accents): wrap the "
    'whole line in cmd, for example cmd /c "uv run python -m companion {example}".'
)


class Formatter(argparse.HelpFormatter):
    """Wraps a one-paragraph description; keeps a multi-line text (examples) as written."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        if "\n" in text:
            return "".join(indent + line for line in text.splitlines(keepends=True))
        return super()._fill_text(text, width, indent)


FORMATTER: Final = Formatter


def examples(*commands: str) -> str:
    """An ``examples:`` epilog, one host command line per argument.

    Args:
        *commands: Each example, after ``uv run python -m companion``.

    Returns:
        The epilog text.
    """
    lines = (f"  {HOST_COMMAND} {command}" for command in commands)
    return "\n".join((EXAMPLES_TITLE, *lines))


def powershell_note(example: str) -> str:
    """How to feed a file on stdin from PowerShell, for ``example`` (after the host command)."""
    return POWERSHELL_STDIN.format(example=example)
