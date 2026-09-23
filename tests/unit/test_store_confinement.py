"""Engine construction, sessions and raw SQL appear only inside the store adapter (AD-13)."""

import ast
from pathlib import Path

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
