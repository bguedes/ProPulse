"""Without a well-formed key the app serves only its error page, and never makes a key up."""

import json
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from alembic import command
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from propulse import composition
from propulse import main as entry
from propulse.adapters.llm.probe import ProbeResult
from propulse.adapters.store import AuditLogRow, StoreAuditSink, StoreSessions, build_engine
from propulse.adapters.store.migrate import migration_config
from propulse.api import app as api_app
from propulse.config.settings import DB_FILE_NAME, DB_KEY_ITEM, Settings
from propulse.observability import emitter
from propulse.ports.errors import (
    StoreBackupFailed,
    StoreError,
    StoreKeyRejected,
    StoreMigrationFailed,
)
from tests.fixtures.boot import VALID_KEY, Probe, green_gate_env

REMEDY_LINE = (
    "PROPULSE_DB_KEY is not set: start ProPulse with `uv run python -m companion start`, "
    "not `docker compose up`\n"
)
MALFORMED_LINE = f"{entry.MALFORMED_KEY_REMEDY}\n"
MALFORMED = ["", "xyz", "g" * 64, VALID_KEY + "0", VALID_KEY[:-1], f" {VALID_KEY[1:]}"]


class NeverServe:
    """Stands in for uvicorn: records the app instead of opening a socket."""

    def __init__(self) -> None:
        self.apps: list[FastAPI] = []

    @property
    def calls(self) -> int:
        return len(self.apps)

    def __call__(self, app: FastAPI) -> None:
        self.apps.append(app)


def _no_probe(url: str, paths: Sequence[str], models: Sequence[str] = ()) -> ProbeResult:
    raise AssertionError("the inference probe must not run")


def _error_page(serve: NeverServe) -> str:
    [app] = serve.apps
    response = TestClient(app).get("/")
    assert response.status_code == 503
    return response.text


def test_missing_key_serves_the_error_page_with_the_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    serve = NeverServe()

    assert entry.main(serve, probe=_no_probe) == entry.EXIT_OK

    captured = capsys.readouterr()
    assert captured.err == REMEDY_LINE
    assert serve.calls == 1
    assert "not `docker compose up`" in _error_page(serve)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("value", MALFORMED)
def test_malformed_key_serves_the_error_page_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", value)
    serve = NeverServe()

    assert entry.main(serve, probe=_no_probe) == entry.EXIT_OK

    captured = capsys.readouterr()
    expected = REMEDY_LINE if value == "" else MALFORMED_LINE  # empty counts as unset
    assert captured.err == expected
    assert serve.calls == 1
    if value.strip():
        assert value not in captured.out
        assert value not in _error_page(serve)


def test_valid_key_serves_then_exits_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("PROPULSE_DB_KEY", VALID_KEY)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    serve = NeverServe()

    assert entry.main(serve) == 0

    assert serve.calls == 1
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

    settings = entry.load_settings()
    assert settings is not None
    assert settings.db_key is None


@pytest.mark.parametrize("value", [None, "not-a-key"], ids=["unset", "malformed"])
def test_bare_compose_boot_writes_nothing_and_records_the_gate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str | None,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    if value is None:
        monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    else:
        monkeypatch.setenv("PROPULSE_DB_KEY", value)

    assert entry.main(NeverServe(), probe=_no_probe) == entry.EXIT_OK

    captured = capsys.readouterr()
    assert captured.err == (REMEDY_LINE if value is None else MALFORMED_LINE)
    [line] = _stdout_entries(captured.out)
    assert line["event"] == entry.GATE_EVENT
    assert line["payload"] == {
        "keychain": "fail",
        "cv_location": "blocked",
        "local_inference": "blocked",
    }
    assert list(tmp_path.iterdir()) == []


OTHER_KEY = "fedcba9876543210" * 4
KEY_REJECTED_LINE = (
    "the database key does not open propulse.db: restore the original propulse/db-key "
    "keychain item, or, if propulse.db is not a ProPulse database, move it aside; ProPulse will "
    "not replace the key\n"
)
MIGRATION_FAILED_LINE = f"{entry.MIGRATION_FAILED_REMEDY}\n"
BACKUP_FAILED_LINE = f"{entry.BACKUP_FAILED_REMEDY}\n"
DATA_DIR_LINE = (
    "the data directory /data is not usable: start ProPulse with "
    "`uv run python -m companion start`\n"
)


class MigratedWhenServing:
    """A spy ``serve`` that reads the store, on its own engine, when boot reaches it."""

    def __init__(self, db_path: Path, key: str) -> None:
        self.db_path = db_path
        self.key = key
        self.versions: list[list[str]] = []

    def __call__(self, app: FastAPI) -> None:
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


def test_serve_runs_only_after_the_migration_committed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    serve = MigratedWhenServing(tmp_path / DB_FILE_NAME, VALID_KEY)

    assert entry.main(serve) == entry.EXIT_OK

    assert serve.versions == [["0028"]]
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

    def scan_while_open(app: FastAPI) -> None:  # the engine is still open: the sidecars exist
        seen_while_open.append(_assert_no_plaintext(tmp_path))

    assert entry.main(scan_while_open) == entry.EXIT_OK

    assert seen_while_open == [[DB_FILE_NAME, f"{DB_FILE_NAME}-shm", f"{DB_FILE_NAME}-wal"]]
    assert DB_FILE_NAME in _assert_no_plaintext(tmp_path)


def test_wrong_key_serves_the_key_remedy_and_leaves_the_database_untouched(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    assert entry.main(NeverServe()) == entry.EXIT_OK
    db_file = tmp_path / DB_FILE_NAME
    before = db_file.read_bytes()
    capsys.readouterr()
    _boot(monkeypatch, tmp_path, OTHER_KEY)
    serve = NeverServe()

    assert entry.main(serve, probe=_no_probe) == entry.EXIT_OK

    assert serve.calls == 1
    captured = capsys.readouterr()
    assert captured.err == KEY_REJECTED_LINE
    assert OTHER_KEY not in captured.err
    assert str(tmp_path) not in captured.err
    assert "restore the original propulse/db-key keychain item" in _error_page(serve)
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
    serve = NeverServe()

    assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

    assert serve.calls == 0
    captured = capsys.readouterr()
    assert captured.err == f"{entry.DATA_DIR_REMEDY} (SQLITE_CANTOPEN)\n"  # the driver's code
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
    serve = NeverServe()

    assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

    assert serve.calls == 0
    assert capsys.readouterr().err == DATA_DIR_LINE


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions, which root ignores",
)
def test_a_read_only_data_dir_exits_3_with_the_data_dir_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    data_dir = tmp_path / "read-only"
    data_dir.mkdir()
    data_dir.chmod(0o555)
    try:
        _boot(monkeypatch, data_dir)
        serve = NeverServe()

        assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

        assert serve.calls == 0
        captured = capsys.readouterr()
        assert captured.err == DATA_DIR_LINE
        assert str(tmp_path) not in captured.err
        assert list(data_dir.iterdir()) == []
    finally:
        data_dir.chmod(0o755)


def test_a_failed_migration_exits_3_with_its_own_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def fail(engine: object) -> None:
        raise StoreMigrationFailed("the schema migration failed")

    monkeypatch.setattr(entry, "run_migrations", fail)
    _boot(monkeypatch, tmp_path)
    serve = NeverServe()

    assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

    assert serve.calls == 0
    captured = capsys.readouterr()
    assert captured.err == MIGRATION_FAILED_LINE
    assert MIGRATION_FAILED_LINE != DATA_DIR_LINE
    assert str(tmp_path) not in captured.err


def _behind_database(data_dir: Path, revision: str = "0021") -> None:
    engine = build_engine(data_dir / DB_FILE_NAME, VALID_KEY)
    try:
        with engine.begin() as connection:
            command.upgrade(migration_config(connection), revision)
    finally:
        engine.dispose()


def test_a_pending_migration_is_backed_up_before_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _behind_database(tmp_path)
    before = (tmp_path / DB_FILE_NAME).read_bytes()
    _boot(monkeypatch, tmp_path)

    assert entry.main(NeverServe()) == entry.EXIT_OK

    backup = tmp_path / f"{DB_FILE_NAME}.0021.bak"
    assert backup.read_bytes() == before
    assert not before.startswith(b"SQLite format 3\x00")


def test_a_failed_backup_refuses_to_migrate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    migrated: list[object] = []

    def fail(engine: object, db_path: Path) -> None:
        raise StoreBackupFailed("the database could not be backed up before its migration")

    monkeypatch.setattr(entry, "backup_before_migration", fail)
    monkeypatch.setattr(entry, "run_migrations", migrated.append)
    _boot(monkeypatch, tmp_path)
    serve = NeverServe()

    assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

    assert migrated == []
    assert serve.calls == 0
    captured = capsys.readouterr()
    assert captured.err == BACKUP_FAILED_LINE
    assert str(tmp_path) not in captured.err


def test_the_key_remedies_are_built_from_the_shared_names() -> None:
    assert f"does not open {DB_FILE_NAME}" in entry.KEY_REJECTED_REMEDY
    assert f"restore the original {DB_KEY_ITEM} keychain item" in entry.KEY_REJECTED_REMEDY
    assert "not a ProPulse database, move it aside" in entry.KEY_REJECTED_REMEDY
    assert DB_KEY_ITEM in entry.KEYCHAIN_STATUS_REMEDIES["key_missing_for_existing_db"]


class BoomError(Exception):
    pass


def _raise(error: Exception) -> Callable[..., None]:
    def fail(*args: object) -> None:
        raise error

    return fail


@pytest.mark.parametrize(
    ("migrate_error", "serve_error", "expected"),
    [
        (None, None, entry.EXIT_OK),
        (StoreKeyRejected("rejected"), None, entry.EXIT_OK),
        (StoreError("failed"), None, entry.EXIT_STORE_UNUSABLE),
        (None, BoomError("serve failed"), None),
    ],
    ids=["shutdown", "key-rejected", "store-error", "serve-raises"],
)
def test_the_engine_is_always_disposed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    migrate_error: Exception | None,
    serve_error: Exception | None,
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
    serve: Callable[[FastAPI], None] = NeverServe() if serve_error is None else _raise(serve_error)

    if expected is None:
        with pytest.raises(BoomError):
            entry.main(serve)
    else:
        assert entry.main(serve) == expected

    assert disposed == [True]


def _stdout_entries(captured: str) -> list[dict[str, object]]:
    """The JSON events on stdout; the start's list of hosted roles is checked and left out."""
    lines = captured.splitlines()
    assert "Roles that leave the machine: none - everything runs locally" in lines
    return [json.loads(line) for line in lines if line.startswith("{")]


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

    assert entry.main(NeverServe()) == entry.EXIT_OK

    line, gate = _stdout_entries(capsys.readouterr().out)
    assert gate["event"] == entry.GATE_EVENT
    assert line["event"] == "store.migrated"
    assert line["component"] == "store"
    assert line["actor"] == "system"
    assert line["payload"] == {"from_revision": None, "to_revision": "0028"}
    row, gate_row = _audit_rows(tmp_path / DB_FILE_NAME)
    assert gate_row.id == gate["id"]
    assert row.id == line["id"]
    assert row.event == "store.migrated"
    assert json.loads(row.payload) == {"from_revision": None, "to_revision": "0028"}


def test_a_second_boot_records_the_unchanged_revision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    assert entry.main(NeverServe()) == entry.EXIT_OK
    capsys.readouterr()

    assert entry.main(NeverServe()) == entry.EXIT_OK

    line, _ = _stdout_entries(capsys.readouterr().out)
    assert line["payload"] == {"from_revision": "0028", "to_revision": "0028"}
    assert len(_audit_rows(tmp_path / DB_FILE_NAME)) == 4  # two boots, two entries each


def test_the_boot_entries_are_written_before_serve_and_the_sink_is_unwired_after(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)
    sinks_while_serving: list[object] = []
    rows_while_serving: list[int] = []

    def serve(app: FastAPI) -> None:
        sinks_while_serving.append(emitter._EMITTER.settings()[0])
        rows_while_serving.append(len(_audit_rows(tmp_path / DB_FILE_NAME)))

    assert entry.main(serve) == entry.EXIT_OK

    [sink] = sinks_while_serving
    assert isinstance(sink, StoreAuditSink)
    assert emitter._EMITTER.settings()[0] is None
    assert rows_while_serving == [2]  # store.migrated and app.gate_evaluated
    assert len(_audit_rows(tmp_path / DB_FILE_NAME)) == 2


def test_the_sink_is_unwired_when_serve_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path)

    with pytest.raises(BoomError):
        entry.main(_raise(BoomError("serve failed")))

    assert emitter._EMITTER.settings()[0] is None


def test_a_refused_boot_emits_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _boot(monkeypatch, tmp_path / "missing")

    assert entry.main(NeverServe()) == entry.EXIT_STORE_UNUSABLE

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

    assert entry.main(lambda app: sinks.append(emitter._EMITTER.settings()[0])) == entry.EXIT_OK

    [sessions] = built
    [sink] = sinks
    assert isinstance(sink, StoreAuditSink)
    assert sink._audit._writer is sessions._writer


# --------------------------------------------------------------------------- review lot 3 gaps

KEY_CASES = [
    pytest.param({"PROPULSE_DB_KEY": "not-a-key"}, entry.MALFORMED_KEY_REMEDY, id="malformed"),
    *(
        pytest.param({"PROPULSE_KEYCHAIN_STATUS": status}, remedy, id=status)
        for status, remedy in entry.KEYCHAIN_STATUS_REMEDIES.items()
    ),
]


def _keyless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str]) -> None:
    monkeypatch.delenv("PROPULSE_DB_KEY", raising=False)
    monkeypatch.setenv("PROPULSE_DATA_DIR", str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(("env", "remedy"), KEY_CASES)
def test_audit_refuses_each_key_failure_with_its_remedy(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    env: dict[str, str],
    remedy: str,
) -> None:
    _keyless(monkeypatch, tmp_path, env)

    assert entry.main(NeverServe(), argv=["audit"]) == entry.EXIT_NO_KEY

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", f"{remedy}\n")
    assert "not-a-key" not in captured.err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("env", "remedy"), KEY_CASES)
def test_gate_prints_each_key_failure_with_its_remedy(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    env: dict[str, str],
    remedy: str,
) -> None:
    _keyless(monkeypatch, tmp_path, env)

    assert entry.main(NeverServe(), argv=["gate"], probe=_no_probe) == entry.EXIT_NOT_GREEN

    captured = capsys.readouterr()
    keychain = captured.out.splitlines()[0]
    assert keychain.startswith("keychain: fail - ")
    assert keychain.endswith(f"; remedy: {remedy}")
    assert "not-a-key" not in captured.out + captured.err
    assert list(tmp_path.iterdir()) == []


def _green_boot(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> NeverServe:
    green_gate_env(monkeypatch, tmp_path)
    (tmp_path / "inbox" / "cv.docx").write_bytes(b"docx")
    serve = NeverServe()
    assert entry.main(serve, probe=Probe()) == entry.EXIT_OK
    return serve


def test_an_all_green_gate_is_recorded_at_info(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _green_boot(monkeypatch, tmp_path)

    [gate] = [e for e in _stdout_entries(capsys.readouterr().out) if e["event"] == entry.GATE_EVENT]
    assert gate["level"] == "info"
    assert set(gate["payload"].values()) == {"pass"}  # type: ignore[union-attr]


def test_a_raising_cv_check_fails_with_the_exception_type_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*args: object) -> None:
        raise OSError("C:/secret/cv.docx")

    monkeypatch.setattr(composition, "_cv_location", broken)
    serve = _green_boot(monkeypatch, tmp_path)

    check = TestClient(serve.apps[0]).get("/api/gate").json()["data"]["checks"][2]
    assert check["outcome"] == "fail"
    assert (
        check["remedy"] == "the cv_location check raised OSError: fix the cause, then check again"
    )
    assert "secret" not in json.dumps(check)


def test_a_gate_change_after_boot_is_recorded(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    serve = _green_boot(monkeypatch, tmp_path)
    monkeypatch.setattr(api_app, "GATE_TTL_SECONDS", 0.0)
    capsys.readouterr()
    client = TestClient(serve.apps[0])

    client.get("/api/gate")
    (tmp_path / "inbox" / "cv.docx").unlink()
    client.get("/api/gate")
    client.get("/api/gate")

    events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if "{" in line]
    [change] = [event for event in events if event["event"] == entry.GATE_EVENT]
    assert change["level"] == "warning"
    assert change["payload"]["cv_location"] == "fail"


def test_a_store_the_app_cannot_write_exits_3_with_the_ownership_remedy(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    asked: list[tuple[Path, str | None]] = []

    def refusal(path: Path, host: str | None) -> str:
        asked.append((path, host))
        return "chown it"

    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("no engine may be built on a store the app cannot write")

    monkeypatch.setattr(entry, "store_write_refusal", refusal)
    monkeypatch.setattr(entry, "build_engine", never)
    monkeypatch.setenv("PROPULSE_HOST_DATA_DIR", "C:/host/ProPulse")
    _boot(monkeypatch, tmp_path)
    serve = NeverServe()

    assert entry.main(serve) == entry.EXIT_STORE_UNUSABLE

    assert serve.calls == 0
    assert capsys.readouterr().err == "chown it\n"
    assert asked == [(tmp_path / entry.DB_FILE_NAME, "C:/host/ProPulse")]


def test_a_store_error_names_its_sqlite_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    class ReadOnlyError(Exception):
        sqlite_errorname = "SQLITE_READONLY"

    def fail(engine: object) -> None:
        raise StoreError("the schema migration failed") from ReadOnlyError("attempt to write")

    monkeypatch.setattr(entry, "run_migrations", fail)
    _boot(monkeypatch, tmp_path)

    assert entry.main(NeverServe()) == entry.EXIT_STORE_UNUSABLE

    assert capsys.readouterr().err == f"{entry.DATA_DIR_REMEDY} (SQLITE_READONLY)\n"
