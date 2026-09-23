"""The companion's single output channel: one line at a time, to stderr.

``print`` is banned project-wide, and the companion has no structured emitter (that lives in the
container). Callers must never pass a secret: the key and the token are not formatted into any
message anywhere in the companion.
"""

import sys
from typing import TextIO


def say(message: str, stream: TextIO | None = None) -> None:
    """Write one line to stderr (or ``stream``) and flush it.

    Args:
        message: The line to write, without a trailing newline. Must not carry a secret.
        stream: Where to write; defaults to the process's current ``sys.stderr``.
    """
    target = sys.stderr if stream is None else stream
    target.write(f"{message}\n")
    target.flush()


def remedy(problem: str, fix: str, stream: TextIO | None = None) -> None:
    """Write a named-remedy line: what went wrong, then what to do about it.

    Args:
        problem: The condition that stopped the companion.
        fix: The action that resolves it.
        stream: Where to write; defaults to the process's current ``sys.stderr``.
    """
    say(f"propulse companion: {problem}. Remedy: {fix}", stream)
