"""Audit the repository for personal data and secrets, in the tree and in all of history (7.4).

Run it before the first push, and again after any ``git filter-repo``::

    uv run python scripts/audit_personal_data.py

It reads every tracked file and every untracked file that is not ignored, then every added or
removed line of ``git log --all -p``, and every path ever committed. Each pattern of
:data:`PATTERNS` is counted per file (per commit and file for history). A matched value is never
printed: each distinct value is shown as a short SHA-256 fingerprint, with its length, so two
runs can be compared without exposing anything. The local ``.env`` (git-ignored) is read only to
hash its non-empty values, which are then looked for in the tree and the history as text.

The results are reviewed by hand and written up in ``docs/compliance/personal-data-audit.md``:
most hits are expected (fictitious test addresses, sentinel keys, lock-file hashes). The exit
status is 0 whatever is found; it is 2 when git cannot be run.
"""

import hashlib
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
ENV_FILE: Final = ROOT / ".env"
FINGERPRINT: Final = 12
"""Hex characters of a value's SHA-256 shown in place of the value."""
PATTERNS: Final = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
    "phone_fr": re.compile(r"(?:\+33\s?[1-9]|\b0[1-9])(?:[ .-]?\d{2}){4}\b"),
    "phone_intl": re.compile(r"\+\d{1,3}[ .-]?\(?\d{1,4}\)?(?:[ .-]?\d{2,4}){2,4}"),
    "api_key_sk": re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    "langfuse_key": re.compile(r"\b[ps]k-lf-[A-Za-z0-9-]{6,}"),
    "aws_key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "github_token": re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    "google_key": re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    "bearer": re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
    "private_key": re.compile(r"BEGIN [A-Z ]*PRIVATE KEY"),
    "hex64_db_key": re.compile(r"\b[0-9a-f]{64}\b"),
    "author": re.compile("|".join(("bru" + "no", "gue" + "des")), re.IGNORECASE),
}
"""What is looked for: contacts, key shapes, the database key's shape and the author's name."""
SENSITIVE_PATHS: Final = re.compile(
    r"(^|/)\.env($|\.)|\.(docx|pdf|eml|db|sqlite3?)$|(^|/)eval/|corpus", re.IGNORECASE
)
"""Paths that would hold a CV, an e-mail, a store, the corpus or secrets if ever committed."""

type Hits = dict[tuple[str, str], Counter[str]]
"""``(pattern, location)`` to the fingerprints of the values found there, counted."""


def fingerprint(value: str) -> str:
    """A value as it is reported: never itself, only a short hash and its length."""
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:FINGERPRINT]
    return f"{digest}/{len(value)}"


def scan(text: str, location: str, hits: Hits) -> None:
    """Add every match of every pattern in ``text`` to ``hits`` under ``location``."""
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            hits.setdefault((name, location), Counter())[fingerprint(match.group(0))] += 1


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True)
    return done.stdout.decode("utf-8", errors="replace")


def tree_files() -> list[str]:
    """The tracked files and the untracked ones that are not ignored."""
    listed = _git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    return sorted({name for name in listed.split("\0") if name})


def history_lines(log: str) -> Iterable[tuple[str, str]]:
    """``(commit:file, line)`` for each added or removed line of a ``git log -p`` text."""
    commit, path = "?", "?"
    for line in log.splitlines():
        if line.startswith("COMMIT "):
            commit = line.removeprefix("COMMIT ")
        elif line.startswith("+++ b/"):
            path = line.removeprefix("+++ b/")
        elif line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            yield f"{commit}:{path}", line[1:]


def env_values(path: Path = ENV_FILE) -> list[str]:
    """The non-empty values of the local ``.env``; none when it does not exist."""
    if not path.is_file():
        return []
    pairs = (
        line.partition("=")
        for line in path.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )
    return [value.strip() for _, _, value in pairs if value.strip()]


def report(title: str, hits: Hits, say: Callable[[str], None]) -> None:
    """Each pattern's hits, by location, as fingerprints only."""
    say(f"== {title}")
    for name in PATTERNS:
        located = {loc: found for (pattern, loc), found in hits.items() if pattern == name}
        total = sum(sum(found.values()) for found in located.values())
        say(f"{name}: {total} hits in {len(located)} locations")
        for location, found in sorted(located.items()):
            values = ", ".join(f"{value} x{count}" for value, count in sorted(found.items()))
            say(f"   {location}: {values}")


def main(say: Callable[[str], None] = print) -> int:
    """Run the audit and print its report; 2 when git cannot be run."""
    try:
        files = tree_files()
        log = _git("log", "--all", "-p", "--no-color", "--format=COMMIT %h")
        paths = set(_git("log", "--all", "--name-only", "--format=").split())
        deleted = _git("log", "--all", "--diff-filter=D", "--name-only", "--format=").split()
        commits = len(_git("log", "--all", "--format=%h").split())
    except (OSError, subprocess.CalledProcessError) as error:
        say(f"git could not be run: {error}")
        return 2
    texts = {
        name: (ROOT / name).read_bytes().decode("utf-8", errors="replace")
        for name in files
        if (ROOT / name).is_file()
    }
    tree: Hits = {}
    for name, text in texts.items():
        scan(text, name, tree)
    history: Hits = {}
    for location, line in history_lines(log):
        scan(line, location, history)
    report(f"tree: {len(texts)} files", tree, say)
    report(f"history: {commits} commits", history, say)
    say("== paths ever committed that would hold personal data")
    for path in sorted(p for p in paths if SENSITIVE_PATHS.search(p)):
        say(f"   {path}")
    say(f"== deleted paths in history: {len(deleted)}")
    say("== local .env values (fingerprints), found in the tree / in history")
    for value in env_values():
        in_tree = sorted(name for name, text in texts.items() if value in text)
        say(f"   {fingerprint(value)}: tree {len(in_tree)} files, history {value in log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
