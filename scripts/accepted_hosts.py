"""List the careers hosts accepted in the app since the last ToS-drift run (story 8.6b).

The recurring ToS-drift checklist (``docs/compliance/tos-drift-checklist.md``) covers every
host the careers fetcher may read. A file entry adds its row in the same change; an entry
accepted in the app with a host of its own (a Workday tenant, a careers site pasted as a URL)
adds its row at the next run. This script prints those hosts: one line per host of each entry
accepted in the app on or after ``--since`` (by default the date of the checklist's last logged
run, read from its ``## Log`` section only), with its kind, its name, when it was accepted,
when it was revoked if it was (a host accepted and revoked within the window was still read
meanwhile), and its ``robots.txt`` to open. A Greenhouse, Lever or Ashby entry adds no host.

It opens the store read-only, with the key the harness uses (``PROPULSE_DB_KEY``, else the
keychain). It never writes to the store, calls no model and sends no request: the hosts are
read from the declarations only. Stop ProPulse first, so the read is consistent.

Usage::

    uv run python scripts/accepted_hosts.py
    uv run python scripts/accepted_hosts.py --since 2026-10-01
    uv run python scripts/accepted_hosts.py --all

Exit codes: 0 done, 2 a usage error (a malformed date, a data directory that cannot be resolved,
no store, a store that cannot be read).
"""

import argparse
import os
import re
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Final

from pydantic import ValidationError

ROOT: Final = Path(__file__).resolve().parents[1]
SCRIPTS: Final = ROOT / "scripts"
sys.path.insert(0, str(ROOT))
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from eval_ensemble import host_db_key  # noqa: E402

from propulse.domain.registry_proposals import Declaration  # noqa: E402
from propulse.domain.url_proposals import AcceptedHost, accepted_hosts  # noqa: E402

if TYPE_CHECKING:
    from propulse.adapters.store import StoreSessions

CHECKLIST: Final = ROOT / "docs" / "compliance" / "tos-drift-checklist.md"
EXIT_OK: Final = 0
EXIT_USAGE: Final = 2
_LOG_ROW: Final = re.compile(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|", re.MULTILINE)
_LOG_HEADING: Final = re.compile(r"^## Log\s*$", re.MULTILINE)
_NEXT_HEADING: Final = re.compile(r"^#{1,2} ", re.MULTILINE)


class UsageError(Exception):
    """A usage error: one plain line, exit 2."""


def last_logged_run(text: str) -> str | None:
    """The date of the checklist's latest logged run (``YYYY-MM-DD``), or ``None`` without one.

    Only the ``## Log`` section's table is read: a date in any other table is not a run.
    """
    heading = _LOG_HEADING.search(text)
    if heading is None:
        return None
    section = text[heading.end() :]
    following = _NEXT_HEADING.search(section)
    dates = _LOG_ROW.findall(section if following is None else section[: following.start()])
    return max(dates) if dates else None


def parse_day(value: str) -> str:
    """Parse ``YYYY-MM-DD``; argparse turns the failure into a usage error."""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as err:
        raise argparse.ArgumentTypeError("expected a date as YYYY-MM-DD") from err


def host_line(row: AcceptedHost) -> str:
    """One host: ``host  kind  employer  accepted YYYY-MM-DD  https://host/robots.txt``."""
    revoked = "" if row.revoked_at is None else f"  revoked {row.revoked_at[:10]}"
    return (
        f"{row.host}  {row.kind.value}  {row.employer}  accepted {row.accepted_at[:10]}"
        f"{revoked}  https://{row.host}/robots.txt"
    )


def end_line(count: int, since: str | None) -> str:
    """The count, and from when."""
    window = "ever" if since is None else f"since {since}"
    return f"{count} host(s) accepted in the app {window}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List the careers hosts accepted in the app since the last ToS-drift run."
    )
    window = parser.add_mutually_exclusive_group()
    window.add_argument(
        "--since",
        type=parse_day,
        metavar="YYYY-MM-DD",
        help="list hosts accepted on or after this day; the checklist's last run by default",
    )
    window.add_argument("--all", action="store_true", help="list every host accepted in the app")
    return parser


def _say(line: str) -> None:
    print(line)  # noqa: T201 - the script's report goes to the console


def _refuse(message: str) -> int:
    print(message, file=sys.stderr)  # noqa: T201 - one plain line on stderr
    return EXIT_USAGE


def _key() -> str:
    """The database key, from the environment or the keychain.

    Raises:
        UsageError: A setting is invalid, or the keychain refuses.
    """
    from propulse.config.settings import Settings

    try:
        return host_db_key(Settings())
    except ValidationError:  # never echo the values
        raise UsageError("invalid setting(s): check PROPULSE_DB_KEY") from None
    except SystemExit as err:  # the keychain's refusal, as the harness words it
        raise UsageError(f"no database key: {err.code}") from None


def read_declarations(sessions: "StoreSessions") -> list[Declaration]:
    """Every declaration in the store, oldest first."""
    from propulse.adapters.store import StoreEmployerRegistry

    return StoreEmployerRegistry(sessions).declarations()


def _load(data_dir: Path) -> list[Declaration]:
    """The declarations of the store in ``data_dir``, opened read-only.

    Raises:
        UsageError: No store, no key, or a store that cannot be read.
    """
    from propulse.adapters.store import StoreSessions, build_engine
    from propulse.config.settings import DB_FILE_NAME
    from propulse.ports.errors import StoreError

    db_path = data_dir / DB_FILE_NAME
    if not db_path.is_file():  # checked before the keychain is read
        raise UsageError(f"no store at {db_path}: start ProPulse once first")
    key = _key()
    try:
        engine = build_engine(db_path, key, read_only=True)
    except StoreError as err:
        raise UsageError(f"the store could not be opened ({type(err).__name__})") from None
    try:
        return read_declarations(StoreSessions(engine))
    except StoreError as err:
        raise UsageError(f"the store could not be read ({type(err).__name__})") from None
    finally:
        engine.dispose()


def _default_since(checklist: Path) -> str | None:
    try:
        return last_logged_run(checklist.read_text(encoding="utf-8"))
    except OSError:
        return None


def main(argv: Sequence[str] | None = None, *, checklist: Path = CHECKLIST) -> int:
    """Print the hosts accepted in the app since the last logged run, or ``--since``."""
    from companion.launcher import resolve_host_data_dir

    args = _parser().parse_args(argv)
    since: str | None = None if args.all else (args.since or _default_since(checklist))
    try:
        data_dir = resolve_host_data_dir(os.environ)
    except (OSError, RuntimeError, ValueError) as err:
        return _refuse(f"the data directory could not be resolved ({type(err).__name__})")
    try:
        declarations = _load(data_dir)
    except UsageError as err:
        return _refuse(str(err))
    rows = accepted_hosts(declarations, since)
    for row in rows:
        _say(host_line(row))
    _say(end_line(len(rows), since))
    return EXIT_OK


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # a name the console cannot encode stays printable
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    raise SystemExit(main())
