"""Story 7.4: the personal-data audit script reports what it finds, never the values."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "audit_personal_data.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("audit_personal_data", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


audit = _load()
KEY = "sk-" + "planted" + "Value123456"
EMAIL = "someone" + "@" + "example.org"


def test_a_value_is_reported_as_a_fingerprint_never_as_itself() -> None:
    hits: dict[tuple[str, str], object] = {}
    audit.scan(f"x = '{KEY}' # {EMAIL}", "a.py", hits)
    lines: list[str] = []

    audit.report("tree", hits, lines.append)

    text = "\n".join(lines)
    assert "api_key_sk: 1 hits in 1 locations" in text
    assert "email: 1 hits in 1 locations" in text
    assert audit.fingerprint(KEY) in text
    assert KEY not in text and EMAIL not in text


def test_history_lines_name_the_commit_and_the_file() -> None:
    log = "COMMIT abc1234\n+++ b/f.txt\n+added\n-removed\n context\n"

    assert list(audit.history_lines(log)) == [
        ("abc1234:f.txt", "added"),
        ("abc1234:f.txt", "removed"),
    ]


def test_env_values_are_the_non_empty_settings(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("# c\nA=\nB= value \nC=x=y\n", encoding="utf-8")

    assert audit.env_values(env) == ["value", "x=y"]
    assert audit.env_values(tmp_path / "missing") == []


def test_the_audit_runs_on_this_repository_without_printing_env_values() -> None:
    lines: list[str] = []

    assert audit.main(lines.append) == 0
    text = "\n".join(lines)
    assert "== tree:" in text and "== history:" in text
    assert all(value not in text for value in audit.env_values())
