"""Whether the running user may write the store, and the SQLite code behind a store failure.

Commit ``4a45dcb`` pinned the container user to uid 10001. A database created earlier by an
auto-assigned uid (999 on Bruno's machine) with mode 644 is read-only to the new user: SQLite
opens it read-only, the migration fails, and boot used to refuse with a remedy about the data
directory. :func:`unwritable_store` checks the data directory (SQLite and the pre-migration
backup create files there), ``propulse.db`` and its existing side files before the engine is
built, and :func:`ownership_remedy` names each blocked path's owner, the running user and the
exact ``chown`` that fixes it. :func:`with_sqlite_code` adds the SQLite result code
(``SQLITE_READONLY``, ``SQLITE_BUSY``...) to the store-unusable remedies of the boot.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from propulse.adapters.store.backup import SIDE_SUFFIXES

HOST_DIR_PLACEHOLDER: Final = "<the ProPulse data directory>"
CONTAINER_DATA_DIR: Final = "/data"
DATA_DIR_LABEL: Final = "the data directory"
IMAGE: Final = "propulse:local"


@dataclass(frozen=True)
class StoreNotWritable:
    """The store paths the running user may not write, and what to give back to it.

    Attributes:
        blocked: Each unwritable path's label and owner uid, the data directory first.
        targets: Every existing store path, relative to the data directory (``.`` for the
            directory itself), which the fix hands to the running user.
        running_uid: The uid this process runs as.
        running_gid: The gid this process runs as.
    """

    blocked: tuple[tuple[str, int], ...]
    targets: tuple[str, ...]
    running_uid: int
    running_gid: int


def _writable(path: Path) -> bool:
    return os.access(path, os.W_OK)


def unwritable_store(
    db_path: Path,
    *,
    writable: Callable[[Path], bool] = _writable,
    ids: Callable[[], tuple[int, int] | None] | None = None,
) -> StoreNotWritable | None:
    """The store paths under ``db_path`` the running user may not write, or ``None``.

    Args:
        db_path: The database file; a missing one is not checked (it is created later).
        writable: Whether the running user may write a path.
        ids: The running uid and gid, or ``None`` where the platform has none (Windows).

    Returns:
        What is not writable and by whom, or ``None`` when the directory and every existing
        store file are writable, or the platform has no uid.
    """
    running = (ids or _running_ids)()
    if running is None or not db_path.is_file():
        return None
    files = [db_path, *(db_path.with_name(db_path.name + suffix) for suffix in SIDE_SUFFIXES)]
    existing = [path for path in files if path.exists()]
    labelled = [(DATA_DIR_LABEL, db_path.parent), *((path.name, path) for path in existing)]
    blocked = tuple((label, path.stat().st_uid) for label, path in labelled if not writable(path))
    if not blocked:
        return None
    return StoreNotWritable(
        blocked=blocked,
        targets=(".", *(path.name for path in existing)),
        running_uid=running[0],
        running_gid=running[1],
    )


def _running_ids() -> tuple[int, int] | None:
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:
        return None
    return int(getuid()), int(getgid())


def ownership_remedy(problem: StoreNotWritable, host_data_dir: str | None) -> str:
    """The refusal line for ``problem``, with the exact ``chown`` that fixes it.

    Args:
        problem: What is not writable and by whom.
        host_data_dir: The host path mounted at ``/data`` (``PROPULSE_HOST_DATA_DIR``); a
            placeholder is shown when it is unknown.

    Returns:
        One line naming each blocked path and its owner, the running uid, and the command to
        run on the host (Git Bash form; PowerShell drops the ``MSYS_NO_PATHCONV=1`` prefix).
    """
    host = host_data_dir or HOST_DIR_PLACEHOLDER
    owners = ", ".join(f"{label} (uid {uid})" for label, uid in problem.blocked)
    targets = " ".join(
        CONTAINER_DATA_DIR if name == "." else f"{CONTAINER_DATA_DIR}/{name}"
        for name in problem.targets
    )
    command = (
        f'MSYS_NO_PATHCONV=1 docker run --rm -u 0 -v "{host}:{CONTAINER_DATA_DIR}" '
        f"--entrypoint chown {IMAGE} {problem.running_uid}:{problem.running_gid} {targets}"
    )
    return (
        f"the app runs as uid {problem.running_uid} and cannot write {owners}: give the store "
        f"to the app with `{command}` (in PowerShell, without `MSYS_NO_PATHCONV=1`), then start "
        "ProPulse again with `uv run python -m companion start`"
    )


def store_write_refusal(db_path: Path, host_data_dir: str | None) -> str | None:
    """The refusal line when the running user may not write the store, else ``None``.

    Args:
        db_path: The database file.
        host_data_dir: The host path mounted at ``/data`` (``PROPULSE_HOST_DATA_DIR``).
    """
    problem = unwritable_store(db_path)
    return None if problem is None else ownership_remedy(problem, host_data_dir)


def sqlite_error_name(error: BaseException) -> str | None:
    """The SQLite result code named in ``error``'s chain, or ``None``.

    The chain follows ``__cause__``, and ``__context__`` only when it is not suppressed, so a
    code from an earlier error already handled is never reported.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for candidate in (current, getattr(current, "orig", None)):
            name = getattr(candidate, "sqlite_errorname", None)
            if name:
                return str(name)
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__suppress_context__:
            current = None
        else:
            current = current.__context__
    return None


def with_sqlite_code(remedy: str, error: BaseException) -> str:
    """``remedy`` followed by the SQLite result code behind ``error``, when there is one."""
    name = sqlite_error_name(error)
    return remedy if name is None else f"{remedy} ({name})"
