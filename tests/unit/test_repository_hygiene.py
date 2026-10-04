"""No CV document is tracked in git, except the synthetic persona's fixtures; nor is the real
employer registry, only its example.
"""

import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCUMENT_SUFFIXES = frozenset({".pdf", ".docx"})
FIXTURE_DIR = PurePosixPath("tests/fixtures/cv")


def offending(tracked: Iterable[str]) -> list[str]:
    """The tracked ``.pdf`` and ``.docx`` files outside the persona's fixture folder."""
    return [
        path
        for path in tracked
        if PurePosixPath(path).suffix.lower() in DOCUMENT_SUFFIXES
        and not PurePosixPath(path).is_relative_to(FIXTURE_DIR)
    ]


def _tracked() -> list[str]:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    listed = subprocess.run(
        [git, "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=False
    )
    if listed.returncode != 0:
        pytest.skip("not a git checkout")
    return [name for name in listed.stdout.decode("utf-8").split("\0") if name]


def test_no_cv_document_is_tracked_outside_the_fixtures() -> None:
    assert offending(_tracked()) == []


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["docs/cv.pdf"], ["docs/cv.pdf"]),
        (["tests/unit/cv.DOCX"], ["tests/unit/cv.DOCX"]),
        (["tests/fixtures/cv/alex_example.pdf", "tests/fixtures/cv/alex_example.docx"], []),
        (["tests/fixtures/cvx/real.pdf"], ["tests/fixtures/cvx/real.pdf"]),
        (["README.md", "propulse/main.py"], []),
    ],
)
def test_the_rule_catches_a_document_outside_the_fixture_folder(
    paths: list[str], expected: list[str]
) -> None:
    assert offending(paths) == expected


def test_only_the_example_employer_registry_is_tracked_under_config() -> None:
    tracked = [path for path in _tracked() if PurePosixPath(path).parts[0] == "config"]

    assert set(tracked) <= {"config/employers.example.toml"}


PRIVATE = (
    "criteria.toml",
    "samples/digest.eml",
    "tests/fixtures/careers/captured/MAPPING.local.md",
)
"""Personal files that live in the working folder: a user's criteria, the real job-alert
e-mails, and the local key back from the anonymised careers captures (story 7.4)."""


@pytest.mark.parametrize("path", PRIVATE)
def test_a_private_file_is_ignored_and_never_tracked(path: str) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    ignored = subprocess.run(
        [git, "check-ignore", "--no-index", "-q", path], cwd=REPO_ROOT, check=False
    )

    assert ignored.returncode == 0
    tracked = _tracked()
    assert path not in tracked
    assert not [name for name in tracked if name.startswith("samples/")]


def test_the_private_ignore_rules_are_anchored_to_the_repository_root() -> None:
    rules = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert "/criteria.toml" in rules
    assert "/samples/" in rules
