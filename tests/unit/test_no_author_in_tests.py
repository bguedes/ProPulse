"""Story 7.4: no test, fixture or frontend test carries the author's name.

Test data uses the fictitious persona ("Alex Example") or neutral values, and prose says "the
user". The one exception is the quoted audit actor value, a domain constant.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.author import ACTOR_LITERAL, AUTHOR

REPO_ROOT = Path(__file__).resolve().parents[2]
SCOPES = ("tests", "frontend/tests")


def _files() -> list[Path]:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    listed = subprocess.run(
        [git, "ls-files", "-z", "--cached", "--others", "--exclude-standard", *SCOPES],
        cwd=REPO_ROOT,
        capture_output=True,
        check=False,
    )
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    names = sorted({name for name in listed.stdout.decode("utf-8").split("\0") if name})
    return [REPO_ROOT / name for name in names if (REPO_ROOT / name).is_file()]


def offending(text: str) -> list[str]:
    """The lines of ``text`` naming the author, the quoted actor value set aside."""
    return [line for line in text.splitlines() if AUTHOR.search(ACTOR_LITERAL.sub("", line))]


def test_the_check_allows_the_actor_value_and_nothing_else() -> None:
    actor = "bru" + "no"

    assert offending(f"actor=\"{actor}\"\nactor = '{actor}'") == []
    assert offending(f"/Users/{actor}/x") != []
    assert offending(f"{actor.title()} {('gue' + 'des').upper()}") != []


def test_no_test_file_names_the_author() -> None:
    files = _files()
    found = {
        str(path.relative_to(REPO_ROOT)): lines
        for path in files
        if (lines := offending(path.read_bytes().decode("utf-8", errors="replace")))
    }

    assert files
    assert found == {}
