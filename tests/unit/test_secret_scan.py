"""Story 7.4: the secret scan fails on a new key, passes on the reviewed baseline, runs in CI.

The planted keys are built at run time, so this file never holds one the scan would flag. Each
is written to a temporary file outside the repository and given to the same hook CI runs,
``detect-secrets-hook``, with a copy of ``.secrets.baseline``: the hook may rewrite the baseline
it is given, and the suite must never touch the tracked one. The hook names the file and the
line, never the value. The baseline itself must match its justification document.
"""

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE = REPO_ROOT / ".secrets.baseline"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
BASELINE_DOC = REPO_ROOT / "docs" / "compliance" / "secrets-baseline.md"
PRE_COMMIT = REPO_ROOT / ".pre-commit-config.yaml"
SCAN_STEP = (
    "git ls-files -z | xargs -0 uv run --locked detect-secrets-hook --baseline .secrets.baseline"
)
FOUND = 1
"""The hook's exit status when a file holds a secret the baseline does not list."""
KEYWORD = "Secret Keyword"
ENTROPY = "Base64 High Entropy String"
NEWLINE = "\n"


def _random(label: str, length: int) -> str:
    """A fixed, high-entropy token: the same on every run, never a real key."""
    digest = hashlib.sha512(f"propulse-7.4-{label}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")[:length]


def _scan(
    tmp_path: Path, content: str, name: str = "planted.py", *, as_json: bool = False
) -> subprocess.CompletedProcess[str]:
    planted = tmp_path / name
    planted.write_text(content, encoding="utf-8")
    baseline = tmp_path / "baseline.json"
    shutil.copyfile(BASELINE, baseline)
    options = ["--json"] if as_json else []
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "detect_secrets.pre_commit_hook",
            *options,
            "--baseline",
            str(baseline),
            str(planted),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _types(scanned: subprocess.CompletedProcess[str]) -> set[str]:
    """The secret types the hook's ``--json`` report names."""
    results: dict[str, list[dict[str, object]]] = json.loads(scanned.stdout)["results"]
    return {str(entry["type"]) for entries in results.values() for entry in entries}


def _assignment(name: str, value: str) -> str:
    """The line ``<name> = "<value>"``, as a key pasted into a source file reads."""
    return f'{name} = "{value}"{NEWLINE}'


PLANTED = {
    "anthropic": _assignment("KEY", "sk-ant-api03-" + _random("anthropic", 86)),
    "openai": _assignment("OPENAI_API_KEY", "sk-proj-" + _random("openai", 64)),
    "langfuse": _assignment("LANGFUSE_SECRET_KEY", "sk-lf-" + _random("langfuse", 36)),
    "db-key": _assignment("PROPULSE_DB_KEY", hashlib.sha256(b"7.4").hexdigest()),
}


@pytest.mark.parametrize("kind", sorted(PLANTED))
def test_a_planted_key_fails_the_scan_naming_the_file_and_line(tmp_path: Path, kind: str) -> None:
    content = "# a test file" + NEWLINE + PLANTED[kind]

    scanned = _scan(tmp_path, content)

    assert scanned.returncode == FOUND
    assert "planted.py:2" in scanned.stdout
    secret = PLANTED[kind].split('"')[1]
    assert secret not in scanned.stdout + scanned.stderr


CONFIG_FILES = {
    "env": (
        ".env",
        "ANTHROPIC_API_KEY=sk-ant-api03-" + _random("env", 60) + NEWLINE,
        {KEYWORD, ENTROPY},
    ),
    "env-password": (".env", "IMAP_PASSWORD=" + "hunter" + "2letmein" + NEWLINE, {KEYWORD}),
    "toml": (
        "config.toml",
        NEWLINE.join(["[langfuse]", "secret" + f'_key = "sk-lf-{_random("toml", 60)}"', ""]),
        {KEYWORD, ENTROPY},
    ),
    "yaml": (
        "compose.yaml",
        NEWLINE.join(
            [
                "services:",
                "  app:",
                "    environment:",
                f"      OPENAI_API_KEY: sk-proj-{_random('yaml', 60)}",
                "",
            ]
        ),
        {KEYWORD, ENTROPY},
    ),
}
"""Unquoted ``.env`` lines, TOML and YAML: where a key would be pasted by hand."""


@pytest.mark.parametrize("case", sorted(CONFIG_FILES))
def test_a_planted_key_in_a_config_file_fails_the_scan_with_its_type(
    tmp_path: Path, case: str
) -> None:
    name, content, expected = CONFIG_FILES[case]

    scanned = _scan(tmp_path, content, name, as_json=True)

    assert scanned.returncode == FOUND
    assert _types(scanned) >= expected


def test_the_scan_never_rewrites_the_tracked_baseline(tmp_path: Path) -> None:
    before = BASELINE.read_bytes()

    _scan(tmp_path, PLANTED["anthropic"])
    _scan(tmp_path, 'MESSAGE = "nothing to see"' + NEWLINE)

    assert BASELINE.read_bytes() == before


def test_a_file_without_a_secret_passes(tmp_path: Path) -> None:
    scanned = _scan(tmp_path, 'MESSAGE = "nothing to see"' + NEWLINE)

    assert scanned.returncode == 0, scanned.stdout


def test_the_baseline_lists_only_test_files_and_fixtures() -> None:
    results: dict[str, list[dict[str, object]]] = json.loads(BASELINE.read_text("utf-8"))["results"]

    assert results
    assert all(path.startswith("tests/") for path in results)
    assert all("\\" not in path for path in results)
    assert all(not entry.get("is_secret") for entries in results.values() for entry in entries)


def _listed() -> set[str]:
    """The tracked files and the untracked ones that are not ignored."""
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    listed = subprocess.run(
        [git, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    return {name for name in listed.stdout.decode("utf-8").split("\0") if name}


def test_every_baseline_entry_is_justified_and_current() -> None:
    results: dict[str, list[object]] = json.loads(BASELINE.read_text("utf-8"))["results"]
    doc = " ".join(BASELINE_DOC.read_text(encoding="utf-8").split())
    counts = re.search(r"holds (\d+) entries in (\d+) files", doc)

    assert counts is not None
    assert (int(counts.group(1)), int(counts.group(2))) == (
        sum(len(entries) for entries in results.values()),
        len(results),
    )
    assert [path for path in results if f"`{path}`" not in doc] == []
    assert sorted(set(results) - _listed()) == []


def test_ci_scans_the_tracked_files_before_the_tests() -> None:
    text = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "name: secret-scan" in text
    assert SCAN_STEP in text
    assert text.index(SCAN_STEP) < text.index("uv run --locked pytest")


def test_the_opt_in_pre_commit_hook_scans_with_the_same_baseline() -> None:
    text = PRE_COMMIT.read_text(encoding="utf-8")

    assert "detect-secrets-hook" in text
    assert "--baseline" in text
    assert ".secrets.baseline" in text


def test_env_example_ships_every_key_without_a_value() -> None:
    settings = [
        line
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert settings
    assert all(line.endswith("=") and line.count("=") == 1 for line in settings)
