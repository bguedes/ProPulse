"""Command line: ``uv run python -m companion start``."""

import argparse
from collections.abc import Sequence

from companion import launcher


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the command line and run the chosen command.

    Args:
        argv: The arguments after the program name; ``sys.argv[1:]`` by default.

    Returns:
        The process exit code.
    """
    parser = argparse.ArgumentParser(
        prog="python -m companion", description="The ProPulse host companion."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("start", help="fetch the key, start the protocol, run Docker Compose")
    parser.parse_args(argv)
    return launcher.start()


if __name__ == "__main__":
    raise SystemExit(main())
