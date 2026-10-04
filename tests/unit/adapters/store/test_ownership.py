"""A store owned by an older container user says so (quick fix, 2026-10-03)."""

from pathlib import Path

from propulse.adapters.store.ownership import (
    DATA_DIR_LABEL,
    HOST_DIR_PLACEHOLDER,
    StoreNotWritable,
    ownership_remedy,
    sqlite_error_name,
    store_write_refusal,
    unwritable_store,
    with_sqlite_code,
)

IDS = (10001, 10001)


def _store(tmp_path: Path, *names: str) -> Path:
    for name in names:
        (tmp_path / name).write_bytes(b"x")
    return tmp_path / "propulse.db"


def test_a_writable_store_passes(tmp_path: Path) -> None:
    db = _store(tmp_path, "propulse.db", "propulse.db-wal")

    assert unwritable_store(db, writable=lambda path: True, ids=lambda: IDS) is None


def test_a_missing_database_is_not_checked(tmp_path: Path) -> None:
    db = tmp_path / "propulse.db"

    assert unwritable_store(db, writable=lambda path: False, ids=lambda: IDS) is None


def test_a_platform_without_uids_is_not_checked(tmp_path: Path) -> None:
    db = _store(tmp_path, "propulse.db")

    assert unwritable_store(db, writable=lambda path: False, ids=lambda: None) is None


def test_every_blocked_path_is_named_with_its_owner_directory_first(tmp_path: Path) -> None:
    db = _store(tmp_path, "propulse.db", "propulse.db-shm")

    problem = unwritable_store(db, writable=lambda path: False, ids=lambda: IDS)

    assert problem is not None
    assert [label for label, _ in problem.blocked] == [
        DATA_DIR_LABEL,
        "propulse.db",
        "propulse.db-shm",
    ]
    assert dict(problem.blocked)["propulse.db"] == db.stat().st_uid
    assert (problem.running_uid, problem.running_gid) == IDS


def test_an_unwritable_directory_alone_is_caught(tmp_path: Path) -> None:
    db = _store(tmp_path, "propulse.db")

    problem = unwritable_store(db, writable=lambda path: path != tmp_path, ids=lambda: IDS)

    assert problem is not None
    assert [label for label, _ in problem.blocked] == [DATA_DIR_LABEL]


def test_the_fix_covers_the_directory_and_every_existing_store_file(tmp_path: Path) -> None:
    db = _store(tmp_path, "propulse.db", "propulse.db-wal")

    problem = unwritable_store(
        db, writable=lambda path: not path.name.endswith("-wal"), ids=lambda: IDS
    )

    assert problem is not None
    assert [label for label, _ in problem.blocked] == ["propulse.db-wal"]
    assert problem.targets == (".", "propulse.db", "propulse.db-wal")


def test_the_remedy_names_each_owner_and_the_exact_chown() -> None:
    problem = StoreNotWritable(
        blocked=(("propulse.db", 999), ("propulse.db-shm", 0)),
        targets=(".", "propulse.db", "propulse.db-shm"),
        running_uid=10001,
        running_gid=10001,
    )

    line = ownership_remedy(problem, "C:/Users/me/AppData/Local/ProPulse")

    assert (
        "runs as uid 10001 and cannot write propulse.db (uid 999), propulse.db-shm (uid 0)" in line
    )
    assert (
        'MSYS_NO_PATHCONV=1 docker run --rm -u 0 -v "C:/Users/me/AppData/Local/ProPulse:/data" '
        "--entrypoint chown propulse:local 10001:10001 "
        "/data /data/propulse.db /data/propulse.db-shm"
    ) in line
    assert "in PowerShell, without `MSYS_NO_PATHCONV=1`" in line
    assert "older" not in line
    assert "uv run python -m companion start" in line


def test_an_unknown_host_dir_shows_a_placeholder() -> None:
    problem = StoreNotWritable((("propulse.db", 999),), (".", "propulse.db"), 10001, 10001)

    assert f'-v "{HOST_DIR_PLACEHOLDER}:/data"' in ownership_remedy(problem, None)


def test_store_write_refusal_is_none_for_a_missing_store(tmp_path: Path) -> None:
    assert store_write_refusal(tmp_path / "propulse.db", "C:/x") is None


class _DriverError(Exception):
    sqlite_errorname = "SQLITE_BUSY"


class _WrappedError(Exception):
    def __init__(self, orig: BaseException) -> None:
        super().__init__("wrapped")
        self.orig = orig


def test_the_sqlite_code_is_found_through_the_cause_chain() -> None:
    try:
        try:
            raise _WrappedError(_DriverError("database is locked"))
        except _WrappedError as wrapped:
            raise RuntimeError("the schema migration failed") from wrapped
    except RuntimeError as err:
        assert sqlite_error_name(err) == "SQLITE_BUSY"
        assert with_sqlite_code("remedy", err) == "remedy (SQLITE_BUSY)"


def test_a_suppressed_context_is_not_searched() -> None:
    try:
        try:
            raise _DriverError("an earlier, handled error")
        except _DriverError:
            raise RuntimeError("unrelated") from None
    except RuntimeError as err:
        assert sqlite_error_name(err) is None


def test_no_sqlite_code_leaves_the_remedy_as_it_is() -> None:
    assert with_sqlite_code("remedy", RuntimeError("other")) == "remedy"
