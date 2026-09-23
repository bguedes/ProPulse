"""The container refuses to start without a well-formed key, and never makes one up."""

import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from propulse import main as entry
from propulse.adapters.store import AuditLogRow, StoreAuditSink, StoreSessions, build_engine
from propulse.config.settings import DB_FILE_NAME, Settings
from propulse.observability import emitter
from propulse.ports.errors import StoreError, StoreKeyRejected

REPO_ROOT = Path(__file__).resolve().parents[2]
VALID_KEY = "0123456789abcdef" * 4
REMEDY_LINE = (
    "PROPULSE_DB_KEY is not set: start ProPulse with `uv run python -m companion start`, "
    "not `docker compose up`\n"
)
SUBPROCESS_TIMEOUT_SECONDS = 60
MALFORMED = ["", "abc", "g" * 64, VALID_KEY + "0", VALID_KEY[:-1], f" {VALID_KEY[1:]}"]


class NeverWait:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


def test_missing_key_exits_non_zero_with_the_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    wait = NeverWait()

    assert entry.main(wait) != 0

    captured = capsys.readouterr()
    assert captured.err == REMEDY_LINE
    assert captured.out == ""
    assert wait.calls == 0


@pytest.mark.parametrize("value", MALFORMED)
def test_malformed_key_exits_non_zero_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", value)
    wait = NeverWait()

    assert entry.main(wait) != 0

    captured = capsys.readouterr()
    assert captured.err == REMEDY_LINE
    assert wait.calls == 0


def test_valid_key_waits_then_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    wait = NeverWait()

    assert entry.main(wait) == 0

    assert wait.calls == 1
    assert capsys.readouterr().err == ""


def test_settings_hold_the_key_as_a_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY.upper())

    settings = Settings()

    assert settings.db_key.get_secret_value() == VALID_KEY.upper()
    assert VALID_KEY.upper() not in repr(settings)
    assert VALID_KEY.upper() not in str(settings)


def test_settings_reject_a_malformed_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", "short")

    with pytest.raises(ValidationError):
        Settings()


def test_settings_ignore_a_dotenv_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(f"PROPULSE_DB_KEY={VALID_KEY}\n", encoding="utf-8")

    assert entry.load_settings() is None


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_wait_ends_on_a_shutdown_signal_and_restores_handlers(signum: int) -> None:
    before = {sig: signal.getsignal(sig) for sig in entry.SHUTDOWN_SIGNALS}
    stop = threading.Event()

    def deliver() -> None:
        handler = signal.getsignal(signum)
        assert callable(handler)
        handler(signum, None)

    timer = threading.Timer(0.2, deliver)
    timer.start()
    entry.wait_for_shutdown(stop)
    timer.join()

    assert stop.is_set()
    assert {sig: signal.getsignal(sig) for sig in entry.SHUTDOWN_SIGNALS} == before


@pytest.mark.parametrize("value", [None, "not-a-key"], ids=["unset", "malformed"])
def test_bare_compose_process_exits_with_the_remedy(value: str | None, tmp_path: Path) -> None:
    env = {name: item for name, item in os.environ.items() if name != "PROPULSE_DB_KEY"}
    if value is not None:
        env["PROPULSE_DB_KEY"] = value
    env["PYTHONPATH"] = str(REPO_ROOT)

    completed = subprocess.run(
        [sys.executable, "-m", "propulse.main"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT_SECONDS,
    )

    assert completed.returncode != 0
    assert completed.stderr.strip() == REMEDY_LINE.strip()
    assert completed.stdout == ""
    assert list(tmp_path.iterdir()) == []


OTHER_KEY = "fedcba9876543210" * 4
KEY_REJECTED_LINE = (
    "the database key does not open propulse.db: restore the original propulse/db-key "
    "keychain item; ProPulse will not replace it\n"
)
DATA_DIR_LINE = (
    "the data directory /data is not usable: start ProPulse with "
    "`uv run python -m companion start`\n"
)


class MigratedWhenWaiting:
    """A spy ``wait`` that reads the store, on its own engine, when boot reaches it."""

    def __init__(self, db_path: Path, key: str) -> None:
        self.db_path = db_path
        self.key = key
        self.versions: list[list[str]] = []

    def __call__(self) -> None:
        engine = build_engine(self.db_path, self.key)
        try:
            with engine.connect() as connection:
                rows = connection.execute(text("SELECT version_num FROM alembic_version"))
                self.versions.append(list(rows.scalars()))
        finally:
            engine.dispose()


def _boot(monkeypatch: pytest.MonkeyPatch, data_dir: Path, key: str = VALID_KEY) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", key)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(data_dir))


def test_settings_default_the_data_dir_to_the_mount(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.delenv("PROPULSE_DATA_DIR", raising=False)

    assert Settings().data_dir == Path("/data")
    assert DB_FILE_NAME == "propulse.db"


def test_wait_runs_only_after_the_migration_committed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    wait = MigratedWhenWaiting(tmp_path / DB_FILE_NAME, VALID_KEY)

    assert entry.main(wait) == entry.EXIT_OK

    assert wait.versions == [["0003"]]
    assert capsys.readouterr().err == ""


def _assert_no_plaintext(directory: Path) -> list[str]:
    files = [path for path in directory.iterdir() if path.is_file()]
    for path in files:
        content = path.read_bytes()
        assert not content.startswith(b"SQLite format 3\x00"), path.name
        assert b"alembic_version" not in content, path.name
    return sorted(path.name for path in files)


def test_first_boot_leaves_only_an_encrypted_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    seen_while_open: list[list[str]] = []

    def scan_while_open() -> None:  # the engine is still open: the sidecars exist
        seen_while_open.append(_assert_no_plaintext(tmp_path))

    assert entry.main(scan_while_open) == entry.EXIT_OK

    assert seen_while_open == [[DB_FILE_NAME, f"{DB_FILE_NAME}-shm", f"{DB_FILE_NAME}-wal"]]
    assert DB_FILE_NAME in _assert_no_plaintext(tmp_path)


def test_wrong_key_exits_2_with_the_key_remedy_and_never_waits(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    assert entry.main(NeverWait()) == entry.EXIT_OK
    db_file = tmp_path / DB_FILE_NAME
    before = db_file.read_bytes()
    capsys.readouterr()
    _boot(monkeypatch, tmp_path, OTHER_KEY)
    wait = NeverWait()

    assert entry.main(wait) == entry.EXIT_KEY_REJECTED

    assert wait.calls == 0
    captured = capsys.readouterr()
    assert captured.err == KEY_REJECTED_LINE
    assert OTHER_KEY not in captured.err
    assert str(tmp_path) not in captured.err
    assert db_file.read_bytes() == before


@pytest.mark.parametrize("unusable", ["missing", "a-file"])
def test_unusable_data_dir_exits_3_with_the_data_dir_remedy(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    unusable: str,
) -> None:
    (tmp_path / "a-file").write_text("", encoding="utf-8")
    _boot(monkeypatch, tmp_path / unusable)
    wait = NeverWait()

    assert entry.main(wait) == entry.EXIT_STORE_UNUSABLE

    assert wait.calls == 0
    captured = capsys.readouterr()
    assert captured.err == DATA_DIR_LINE
    assert str(tmp_path) not in captured.err
    assert VALID_KEY not in captured.err
    assert not (tmp_path / "missing").exists()


def test_any_other_store_error_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def fail(engine: object) -> None:
        raise StoreError("the schema migration failed")

    monkeypatch.setattr(entry, "run_migrations", fail)
    _boot(monkeypatch, tmp_path)
    wait = NeverWait()

    assert entry.main(wait) == entry.EXIT_STORE_UNUSABLE

    assert wait.calls == 0
    assert capsys.readouterr().err == DATA_DIR_LINE


class BoomError(Exception):
    pass


def _raise(error: Exception) -> Callable[..., None]:
    def fail(*args: object) -> None:
        raise error

    return fail


@pytest.mark.parametrize(
    ("migrate_error", "wait_error", "expected"),
    [
        (None, None, entry.EXIT_OK),
        (StoreKeyRejected("rejected"), None, entry.EXIT_KEY_REJECTED),
        (StoreError("failed"), None, entry.EXIT_STORE_UNUSABLE),
        (None, BoomError("wait failed"), None),
    ],
    ids=["shutdown", "key-rejected", "store-error", "wait-raises"],
)
def test_the_engine_is_always_disposed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    migrate_error: Exception | None,
    wait_error: Exception | None,
    expected: int | None,
) -> None:
    disposed: list[bool] = []
    real_build = entry.build_engine

    def tracking_build(db_path: Path, key: str) -> Engine:
        engine = real_build(db_path, key)
        real_dispose = engine.dispose

        def dispose(close: bool = True) -> None:
            disposed.append(True)
            real_dispose(close)

        monkeypatch.setattr(engine, "dispose", dispose)
        return engine

    monkeypatch.setattr(entry, "build_engine", tracking_build)
    if migrate_error is not None:
        monkeypatch.setattr(entry, "run_migrations", _raise(migrate_error))
    _boot(monkeypatch, tmp_path)
    wait: Callable[[], None] = NeverWait() if wait_error is None else _raise(wait_error)

    if expected is None:
        with pytest.raises(BoomError):
            entry.main(wait)
    else:
        assert entry.main(wait) == expected

    assert disposed == [True]


def _stdout_entries(captured: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in captured.splitlines()]


def _audit_rows(db_path: Path) -> list[AuditLogRow]:
    engine = build_engine(db_path, VALID_KEY)
    try:
        with Session(engine) as session:
            return list(session.scalars(select(AuditLogRow).order_by(AuditLogRow.id)))
    finally:
        engine.dispose()


def test_first_boot_records_the_migration_on_stdout_and_in_the_audit_log(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)

    assert entry.main(NeverWait()) == entry.EXIT_OK

    [line] = _stdout_entries(capsys.readouterr().out)
    assert line["event"] == "store.migrated"
    assert line["component"] == "store"
    assert line["actor"] == "system"
    assert line["payload"] == {"from_revision": None, "to_revision": "0003"}
    [row] = _audit_rows(tmp_path / DB_FILE_NAME)
    assert row.id == line["id"]
    assert row.event == "store.migrated"
    assert json.loads(row.payload) == {"from_revision": None, "to_revision": "0003"}


def test_a_second_boot_records_the_unchanged_revision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    assert entry.main(NeverWait()) == entry.EXIT_OK
    capsys.readouterr()

    assert entry.main(NeverWait()) == entry.EXIT_OK

    [line] = _stdout_entries(capsys.readouterr().out)
    assert line["payload"] == {"from_revision": "0003", "to_revision": "0003"}
    assert len(_audit_rows(tmp_path / DB_FILE_NAME)) == 2


def test_the_boot_entry_is_written_before_wait_and_the_sink_is_unwired_after(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    sinks_while_waiting: list[object] = []

    def wait() -> None:
        sinks_while_waiting.append(emitter._EMITTER.settings()[0])

    assert entry.main(wait) == entry.EXIT_OK

    [sink] = sinks_while_waiting
    assert isinstance(sink, StoreAuditSink)
    assert emitter._EMITTER.settings()[0] is None
    assert len(_audit_rows(tmp_path / DB_FILE_NAME)) == 1


def test_the_sink_is_unwired_when_wait_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)

    with pytest.raises(BoomError):
        entry.main(_raise(BoomError("wait failed")))

    assert emitter._EMITTER.settings()[0] is None


def test_a_refused_boot_emits_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path / "missing")

    assert entry.main(NeverWait()) == entry.EXIT_STORE_UNUSABLE

    assert capsys.readouterr().out == ""


def test_boot_builds_one_store_sessions_and_the_sink_writes_through_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    built: list[StoreSessions] = []
    real_sessions = entry.StoreSessions

    def tracking_sessions(engine: Engine) -> StoreSessions:
        sessions = real_sessions(engine)
        built.append(sessions)
        return sessions

    sinks: list[object] = []
    monkeypatch.setattr(entry, "StoreSessions", tracking_sessions)
    _boot(monkeypatch, tmp_path)

    assert entry.main(lambda: sinks.append(emitter._EMITTER.settings()[0])) == entry.EXIT_OK

    [sessions] = built
    [sink] = sinks
    assert isinstance(sink, StoreAuditSink)
    assert sink._audit._writer is sessions._writer
