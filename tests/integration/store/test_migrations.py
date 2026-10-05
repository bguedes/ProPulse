"""Boot migrations: they run on the keyed engine only, and the file is encrypted from birth."""

import ast
import configparser
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import OperationalError

from propulse.adapters.store import run_migrations
from propulse.adapters.store.migrate import MIGRATIONS_DIR
from propulse.ports.errors import (
    StoreError,
    StoreKeyRejected,
    StoreMigrationFailed,
    StoreUnavailable,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALEMBIC_INI = REPO_ROOT / "propulse" / "adapters" / "store" / "alembic.ini"
ENV_PY = MIGRATIONS_DIR / "env.py"
SQLITE_HEADER = b"SQLite format 3\x00"
PLAINTEXT_MARKER = b"alembic_version"
HEAD_REVISION = "0035"
FRESH_TABLES = {
    "alembic_version",
    "audit_log",
    "audit_archive",
    "input_versions",
    "claim_requirements",
    "cost_ledger",
    "offers",
    "criteria_versions",
    "offer_scores",
    "adaptations",
    "watcher_runs",
    "settings",
    "applications",
    "adaptation_rejections",
    "generation_jobs",
    "job_events",
    "answer_drafts",
    "answer_edits",
    "package_snapshots",
    "application_transitions",
    "resolution_attempts",
    "resolution_candidates",
    "posting_reads",
    "posting_match_decisions",
    "careers_health",
    "ensemble_runs",
    "ensemble_candidates",
    "ensemble_fallbacks",
    "ensemble_overrides",
    "employer_probes",
    "employer_declarations",
    "probe_host_backoffs",
    "probe_runs",
    "employer_entry_sitemaps",
    "hidden_offers",
    "observed_forms",
    "prefills",
}

REVISION_TEMPLATE = '''"""A revision that fails after its DDL ran."""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE half_done (id INTEGER PRIMARY KEY)")
    {failure}


def downgrade() -> None:
    pass
'''
SQL_FAILURE = 'op.execute("SELECT * FROM no_such_table")'
PYTHON_FAILURE = 'raise ValueError("not a database error")'

ENGINE_OR_URL_NAMES = frozenset(
    {
        "create_engine",
        "engine_from_config",
        "get_main_option",
        "get_section",
        "get_section_option",
        "make_url",
        "url",
        "sqlalchemy.url",
    }
)


def _scripts_with_failing_revision(tmp_path: Path, failure: str = SQL_FAILURE) -> Path:
    scripts = tmp_path / "scripts"
    shutil.copytree(MIGRATIONS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    revision = REVISION_TEMPLATE.format(failure=failure)
    (scripts / "versions" / "0036_fails.py").write_text(revision, encoding="utf-8")
    return scripts


def _env_constant(name: str) -> str:
    tree = ast.parse(ENV_PY.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and ast.unparse(node.target) == name:
            assert node.value is not None
            value = ast.literal_eval(node.value)
            assert isinstance(value, str)
            return value
    raise AssertionError(f"{name} is not defined in env.py")


def _engine_or_url_uses(tree: ast.AST) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in ENGINE_OR_URL_NAMES:
            found.append(node.id)
        elif isinstance(node, ast.Attribute) and node.attr in ENGINE_OR_URL_NAMES:
            found.append(node.attr)
        elif isinstance(node, ast.alias) and node.name in ENGINE_OR_URL_NAMES:
            found.append(node.name)
        elif isinstance(node, ast.Constant) and node.value in ENGINE_OR_URL_NAMES:
            found.append(str(node.value))
    return found


def _version(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def _assert_encrypted(directory: Path) -> None:
    files = [path for path in directory.rglob("*") if path.is_file()]
    assert files
    for path in files:
        content = path.read_bytes()
        assert not content.startswith(SQLITE_HEADER), path.name
        assert PLAINTEXT_MARKER not in content, path.name
    connection = sqlite3.connect(directory / "propulse.db")
    try:
        with pytest.raises(sqlite3.DatabaseError):
            connection.execute("SELECT count(*) FROM sqlite_master").fetchall()
    finally:
        connection.close()


def test_first_boot_creates_the_database_at_head(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    engine = make_engine()
    assert not db_path.exists()

    run_migrations(engine)

    assert db_path.is_file()
    assert _version(engine) == [HEAD_REVISION]


def test_the_file_is_encrypted_from_birth(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    engine = make_engine()

    run_migrations(engine)
    with engine.connect():  # the engine is open, so the -wal and -shm sidecars are scanned too
        assert (db_path.parent / f"{db_path.name}-wal").exists()
        _assert_encrypted(db_path.parent)
    engine.dispose()

    _assert_encrypted(db_path.parent)


def test_a_failed_migration_leaves_no_plaintext(
    make_engine: Callable[..., Engine], db_path: Path, tmp_path: Path
) -> None:
    scripts = _scripts_with_failing_revision(tmp_path)
    engine = make_engine()

    with pytest.raises(StoreMigrationFailed):
        run_migrations(engine, script_location=scripts)
    with engine.connect():
        _assert_encrypted(db_path.parent)
    engine.dispose()

    _assert_encrypted(db_path.parent)
    assert "half_done" not in _tables(make_engine())


def test_a_failed_revision_on_a_migrated_database_rolls_back_its_ddl(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    first = make_engine()
    run_migrations(first)
    first.dispose()
    scripts = _scripts_with_failing_revision(tmp_path)

    for _ in range(2):  # the next boot fails the same way, never with "already exists"
        engine = make_engine()
        with pytest.raises(StoreMigrationFailed) as raised:
            run_migrations(engine, script_location=scripts)
        assert "already exists" not in str(raised.value.__cause__)
        assert "half_done" not in _tables(engine)
        assert _version(engine) == [HEAD_REVISION]
        engine.dispose()


def test_a_revision_raising_a_plain_exception_is_a_store_error(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    engine = make_engine()
    run_migrations(engine)
    scripts = _scripts_with_failing_revision(tmp_path, PYTHON_FAILURE)

    with pytest.raises(StoreMigrationFailed) as raised:
        run_migrations(engine, script_location=scripts)

    assert isinstance(raised.value.__cause__, ValueError)
    assert "half_done" not in _tables(engine)
    assert _version(engine) == [HEAD_REVISION]


def test_second_boot_is_idempotent(make_engine: Callable[..., Engine]) -> None:
    first = make_engine()
    run_migrations(first)
    tables = _tables(first)
    first.dispose()

    second = make_engine()
    run_migrations(second)

    assert _version(second) == [HEAD_REVISION]
    assert _tables(second) == tables


def test_a_fresh_database_holds_only_the_version_and_audit_tables(
    make_engine: Callable[..., Engine],
) -> None:
    engine = make_engine()

    run_migrations(engine)

    assert _tables(engine) == FRESH_TABLES


def test_run_migrations_reports_the_revision_pair(make_engine: Callable[..., Engine]) -> None:
    engine = make_engine()

    assert run_migrations(engine) == (None, HEAD_REVISION)
    assert run_migrations(engine) == (HEAD_REVISION, HEAD_REVISION)


def test_a_wrong_key_is_rejected_and_the_file_is_unchanged(
    make_engine: Callable[..., Engine], db_path: Path
) -> None:
    first = make_engine()
    run_migrations(first)
    first.dispose()
    before = db_path.read_bytes()

    with pytest.raises(StoreKeyRejected):
        run_migrations(make_engine(engine_key="ab" * 32))

    assert db_path.read_bytes() == before


def test_a_missing_directory_is_unavailable(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    engine = make_engine(path=tmp_path / "missing" / "propulse.db")

    with pytest.raises(StoreUnavailable):
        run_migrations(engine)

    assert not (tmp_path / "missing").exists()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("SQLITE_IOERR_WRITE", StoreUnavailable),
        ("SQLITE_FULL", StoreUnavailable),
        ("SQLITE_READONLY", StoreUnavailable),
        ("SQLITE_ERROR", StoreMigrationFailed),
    ],
)
def test_only_file_errors_are_unavailable_and_the_rest_a_migration_failure(
    make_engine: Callable[..., Engine],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    expected: type[StoreError],
) -> None:
    class DriverError(Exception):
        sqlite_errorname = code

    def fail(config: Config, revision: str) -> None:
        raise OperationalError("CREATE TABLE t (id INTEGER)", {}, DriverError())

    monkeypatch.setattr(command, "upgrade", fail)

    with pytest.raises(StoreError) as raised:
        run_migrations(make_engine())

    assert type(raised.value) is expected


def test_a_broken_script_directory_is_a_store_error(
    make_engine: Callable[..., Engine], tmp_path: Path
) -> None:
    with pytest.raises(StoreError):
        run_migrations(make_engine(), script_location=tmp_path / "no-scripts")


@pytest.mark.parametrize("offline", [False, True], ids=["online", "offline"])
def test_env_refuses_without_an_injected_connection(
    offline: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(StoreError) as raised:
        command.upgrade(Config(str(ALEMBIC_INI)), "head", sql=offline)

    assert str(raised.value) == _env_constant("REFUSAL")
    assert list(tmp_path.iterdir()) == []


def test_alembic_ini_names_no_url() -> None:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(ALEMBIC_INI, encoding="utf-8")

    assert parser.has_option("alembic", "script_location")
    assert "sqlalchemy.url" not in ALEMBIC_INI.read_text(encoding="utf-8")


def test_env_never_builds_an_engine_or_reads_a_url() -> None:
    tree = ast.parse(ENV_PY.read_text(encoding="utf-8"))

    assert _engine_or_url_uses(tree) == []


def test_the_env_scan_catches_engine_and_url_reads() -> None:
    source = (
        "from sqlalchemy import create_engine, engine_from_config\n"
        "create_engine(config.get_main_option('sqlalchemy.url'))\n"
        "engine_from_config(config.get_section(config.config_ini_section))\n"
        "context.config.attributes['url']\n"
    )

    found = set(_engine_or_url_uses(ast.parse(source)))

    assert found == {
        "create_engine",
        "engine_from_config",
        "get_main_option",
        "get_section",
        "sqlalchemy.url",
        "url",
    }


def test_there_is_exactly_one_head() -> None:
    heads = ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_heads()

    assert heads == [HEAD_REVISION]
