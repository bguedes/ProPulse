"""Confinement scans: store internals stay in the store (AD-13), output in observability."""

import ast
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_ROOTS = ("propulse", "companion")
STORE = REPO_ROOT / "propulse" / "adapters" / "store"
CONFINED_CALLS = frozenset({"create_engine", "sessionmaker", "Session", "exec_driver_sql"})
SQLALCHEMY_ALIASES = frozenset({"sqlalchemy", "sa"})


def _confined_name(node: ast.Call) -> str | None:
    """Return the confined name ``node`` calls, or ``None``."""
    func = node.func
    if isinstance(func, ast.Name) and (func.id in CONFINED_CALLS or func.id == "text"):
        return func.id
    if isinstance(func, ast.Attribute):
        if func.attr in CONFINED_CALLS:
            return func.attr
        base = func.value
        if func.attr == "text" and isinstance(base, ast.Name) and base.id in SQLALCHEMY_ALIASES:
            return "text"
    return None


def _hits(root: Path) -> list[tuple[Path, int, str]]:
    found: list[tuple[Path, int, str]] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and (name := _confined_name(node)) is not None:
                found.append((path, node.lineno, name))
    return found


def _all_hits() -> list[tuple[Path, int, str]]:
    return [hit for root in SCANNED_ROOTS for hit in _hits(REPO_ROOT / root)]


def test_confined_calls_appear_only_in_the_store_adapter() -> None:
    outside = [
        f"{path.relative_to(REPO_ROOT)}:{line} calls {name}"
        for path, line, name in _all_hits()
        if not path.is_relative_to(STORE)
    ]

    assert outside == []


def test_the_scan_sees_the_store_itself() -> None:
    names = {name for path, _, name in _all_hits() if path.is_relative_to(STORE)}

    assert {"create_engine", "sessionmaker"} <= names


def test_the_scan_catches_each_confined_call(tmp_path: Path) -> None:
    source = (
        "import sqlalchemy as sa\n"
        "from sqlalchemy import create_engine, text\n"
        "from sqlalchemy.orm import Session, sessionmaker\n"
        "create_engine('sqlite://')\n"
        "sessionmaker()\n"
        "Session()\n"
        "text('SELECT 1')\n"
        "sa.text('SELECT 1')\n"
        "connection.exec_driver_sql('SELECT 1')\n"
        "response.text()\n"
    )
    (tmp_path / "leak.py").write_text(source, encoding="utf-8")

    names = [name for _, _, name in _hits(tmp_path)]

    assert names == [
        "create_engine",
        "sessionmaker",
        "Session",
        "text",
        "text",
        "exec_driver_sql",
    ]


# --------------------------------------------------------------------------- output (AD-18)
# Loggers and stdout belong to the observability ring; stderr also to the composition root,
# for its boot remedies. ``print`` is allowed nowhere. The companion is a host CLI with its
# own console, so these rules scan the ``propulse`` package only.
PROPULSE = REPO_ROOT / "propulse"
OBSERVABILITY = PROPULSE / "observability"
MAIN = PROPULSE / "main.py"
MIGRATION_VERSIONS = PROPULSE / "adapters" / "store" / "migrations" / "versions"
STDERR = "stderr"
# module -> functions that write output, whether called as ``module.fn`` or imported by name
OUTPUT_FUNCTIONS = {
    "logging": frozenset(
        {
            "getLogger",
            "basicConfig",
            "debug",
            "info",
            "warning",
            "warn",
            "error",
            "exception",
            "critical",
            "fatal",
            "log",
        }
    ),
    "traceback": frozenset({"print_exc", "print_exception"}),
    "warnings": frozenset({"warn"}),
    "os": frozenset({"write"}),
}
STREAMS = frozenset({"stdout", "stderr", "__stdout__", "__stderr__"})
AUDIT_DDL = re.compile(r"\b(DROP|ALTER)\b|\bCREATE\s+TRIGGER\b", re.IGNORECASE)
AUDIT_TABLES = re.compile(r"audit_(log|archive)", re.IGNORECASE)


def _module_call(func: ast.expr) -> str | None:
    """Name ``module.fn`` when ``fn`` is an output function of ``module``."""
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.attr in OUTPUT_FUNCTIONS.get(func.value.id, frozenset())
    ):
        return f"{func.value.id}.{func.attr}"
    return None


def _output_name(node: ast.AST) -> str | None:
    """Return the output call, stream or ``print`` that ``node`` uses, or ``None``."""
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "print":
            return "print"
        return _module_call(node.func)
    if (
        isinstance(node, ast.Attribute)
        and node.attr in STREAMS
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    ):
        return node.attr
    if isinstance(node, ast.ImportFrom) and node.module is not None:
        names = STREAMS if node.module == "sys" else OUTPUT_FUNCTIONS.get(node.module, frozenset())
        for alias in node.names:
            if alias.name in names:
                return alias.name if node.module == "sys" else f"{node.module}.{alias.name}"
    return None


def _output_hits(root: Path) -> list[tuple[Path, int, str]]:
    found: list[tuple[Path, int, str]] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (name := _output_name(node)) is not None:
                found.append((path, getattr(node, "lineno", 0), name))
    return found


def _output_allowed(path: Path, name: str) -> bool:
    if name == "print":
        return False
    if path.is_relative_to(OBSERVABILITY):
        return True
    return name == STDERR and path == MAIN


def test_loggers_and_stdout_appear_only_in_observability() -> None:
    outside = [
        f"{path.relative_to(REPO_ROOT)}:{line} uses {name}"
        for path, line, name in _output_hits(PROPULSE)
        if not _output_allowed(path, name)
    ]

    assert outside == []


def test_the_output_scan_sees_the_emitter_and_the_boot_remedies() -> None:
    hits = {(path, name) for path, _, name in _output_hits(PROPULSE)}

    assert (OBSERVABILITY / "emitter.py", "stdout") in hits
    assert (MAIN, "stderr") in hits


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("logging.getLogger(__name__)", "logging.getLogger"),
        ("logging.basicConfig()", "logging.basicConfig"),
        ("logging.debug('x')", "logging.debug"),
        ("logging.info('x')", "logging.info"),
        ("logging.warning('x')", "logging.warning"),
        ("logging.error('x')", "logging.error"),
        ("logging.exception('x')", "logging.exception"),
        ("logging.log(10, 'x')", "logging.log"),
        ("logging.warn('x')", "logging.warn"),
        ("logging.critical('x')", "logging.critical"),
        ("logging.fatal('x')", "logging.fatal"),
        ("from logging import getLogger", "logging.getLogger"),
        ("from logging import info", "logging.info"),
        ("traceback.print_exc()", "traceback.print_exc"),
        ("traceback.print_exception(err)", "traceback.print_exception"),
        ("from traceback import print_exc", "traceback.print_exc"),
        ("warnings.warn('x')", "warnings.warn"),
        ("from warnings import warn", "warnings.warn"),
        ("os.write(1, b'x')", "os.write"),
        ("from os import write", "os.write"),
        ("sys.stdout.write('x')", "stdout"),
        ("sys.stderr.write('x')", "stderr"),
        ("sys.__stdout__.write('x')", "__stdout__"),
        ("sys.__stderr__.write('x')", "__stderr__"),
        ("from sys import stdout", "stdout"),
        ("from sys import __stderr__", "__stderr__"),
        ("print('x')", "print"),
    ],
)
def test_the_output_scan_catches_each_form(tmp_path: Path, statement: str, expected: str) -> None:
    (tmp_path / "leak.py").write_text(f"{statement}\n", encoding="utf-8")

    assert [name for _, _, name in _output_hits(tmp_path)] == [expected]


@pytest.mark.parametrize(
    "statement",
    ["other.getLogger()", "self.stdout", "logger.info('x')", "os.path.join('a')", "file.write()"],
)
def test_the_output_scan_ignores_lookalikes(tmp_path: Path, statement: str) -> None:
    (tmp_path / "fine.py").write_text(f"{statement}\n", encoding="utf-8")

    assert _output_hits(tmp_path) == []


def test_the_output_rules_allow_only_their_homes() -> None:
    assert _output_allowed(OBSERVABILITY / "emitter.py", "stdout")
    assert _output_allowed(OBSERVABILITY / "emitter.py", "getLogger")
    assert _output_allowed(MAIN, "stderr")
    assert not _output_allowed(MAIN, "stdout")
    assert not _output_allowed(MAIN, "getLogger")
    assert not _output_allowed(PROPULSE / "adapters" / "store" / "engine.py", "stderr")
    assert not _output_allowed(OBSERVABILITY / "emitter.py", "print")
    assert not _output_allowed(MAIN, "__stderr__")
    assert not _output_allowed(MAIN, "logging.info")


# --------------------------------------------------------------------------- audit DDL
# SQLite triggers cannot stop schema changes, so SQL text that names audit_log or audit_archive
# together with DROP, ALTER or CREATE TRIGGER may appear only in the migration revisions.


def _audit_ddl_hits(root: Path) -> list[tuple[Path, int]]:
    found: list[tuple[Path, int]] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and AUDIT_TABLES.search(node.value)
                and AUDIT_DDL.search(node.value)
            ):
                found.append((path, node.lineno))
    return found


def test_audit_log_ddl_appears_only_in_migration_revisions() -> None:
    outside = [
        f"{path.relative_to(REPO_ROOT)}:{line}"
        for root in SCANNED_ROOTS
        for path, line in _audit_ddl_hits(REPO_ROOT / root)
        if not path.is_relative_to(MIGRATION_VERSIONS)
    ]

    assert outside == []


def test_the_ddl_scan_sees_the_audit_log_revision() -> None:
    paths = {path for path, _ in _audit_ddl_hits(REPO_ROOT / "propulse")}

    assert MIGRATION_VERSIONS / "0002_audit_log.py" in paths
    assert MIGRATION_VERSIONS / "0003_audit_archive.py" in paths


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ("'DROP TABLE audit_log'", True),
        ("'drop trigger audit_log_no_update'", True),
        ("'ALTER TABLE audit_log ADD COLUMN x'", True),
        ("'CREATE TRIGGER t BEFORE DELETE ON audit_log BEGIN SELECT 1; END'", True),
        ("'SELECT * FROM audit_log'", False),
        ("'DROP TABLE note'", False),
        ("'CREATE INDEX ix ON audit_log (id)'", False),
        ("'DROP TABLE audit_archive'", True),
        ("'drop trigger audit_archive_no_delete'", True),
        ("'ALTER TABLE audit_archive RENAME TO x'", True),
        ("'CREATE TRIGGER t BEFORE UPDATE ON audit_archive BEGIN SELECT 1; END'", True),
        ("'SELECT blob FROM audit_archive'", False),
    ],
)
def test_the_ddl_scan_catches_audit_log_ddl(tmp_path: Path, source: str, caught: bool) -> None:
    (tmp_path / "ddl.py").write_text(f"SQL = {source}\n", encoding="utf-8")

    assert bool(_audit_ddl_hits(tmp_path)) is caught
