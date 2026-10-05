"""The only path to a status change (story 3.11, AD-17): the mark route's service, nothing else.

An Application's status changes only through ``ApplicationTransitionRepository.mark``. These
scans keep every reach for a ``mark`` attribute (a call, a bound reference such as
``cb = store.mark``, or ``getattr(store, "mark")``) inside :mod:`propulse.pipeline.submission`,
the mark route's service, and keep the transition store, its port and that service out of every
other pipeline module, the jobs and the Watcher, so no automated path can ever submit.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED_ROOTS = ("propulse", "companion")
SERVICE = REPO_ROOT / "propulse" / "pipeline" / "submission.py"
PIPELINE = REPO_ROOT / "propulse" / "pipeline"
TRANSITION_METHOD = "mark"
TRANSITION_NAMES = frozenset(
    {"ApplicationTransitionRepository", "StoreApplicationTransitions", "Submission"}
)
TRANSITION_MODULES = frozenset(
    {"propulse.adapters.store.transitions", "propulse.pipeline.submission"}
)
AUTOMATED_PARTS = ("jobs", "watcher", "generation", "scoring", "stages", "worker")
"""Path fragments naming a module that runs on its own: a job, a stage, the Watcher, a worker."""


def _python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def _is_getattr_mark(node: ast.AST) -> bool:
    """``getattr(<x>, "mark", ...)``."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2  # noqa: PLR2004 - the object and the name
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == TRANSITION_METHOD
    )


def _mark_calls(root: Path) -> list[tuple[Path, int]]:
    """Every reach for a ``mark`` attribute under ``root``: a call, a reference or a getattr."""
    found: list[tuple[Path, int]] = []
    for path in _python_files(root):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            attribute = isinstance(node, ast.Attribute) and node.attr == TRANSITION_METHOD
            if attribute or _is_getattr_mark(node):
                found.append((path, node.lineno))  # type: ignore[attr-defined]
    return found


def _transition_imports(path: Path) -> list[str]:
    """The transition names or modules ``path`` imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module is not None:
            if node.module in TRANSITION_MODULES:
                found.append(node.module)
            found.extend(alias.name for alias in node.names if alias.name in TRANSITION_NAMES)
        elif isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names if alias.name in TRANSITION_MODULES)
    return found


def test_only_the_mark_routes_service_calls_the_transition_method() -> None:
    calls = [hit for root in SCANNED_ROOTS for hit in _mark_calls(REPO_ROOT / root)]

    outside = [f"{path.relative_to(REPO_ROOT)}:{line}" for path, line in calls if path != SERVICE]
    assert outside == []
    assert [path for path, _ in calls] == [SERVICE]  # the scan sees the one legitimate call


def test_no_other_pipeline_module_imports_the_transitions() -> None:
    importers = {
        str(path.relative_to(REPO_ROOT)): names
        for path in _python_files(PIPELINE)
        if path != SERVICE and (names := _transition_imports(path))
    }

    assert importers == {}


def test_no_job_stage_worker_or_watcher_module_imports_the_transitions() -> None:
    automated = [
        path
        for root in SCANNED_ROOTS
        for path in _python_files(REPO_ROOT / root)
        if any(part in str(path.relative_to(REPO_ROOT)) for part in AUTOMATED_PARTS)
    ]
    importers = {
        str(path.relative_to(REPO_ROOT)): names
        for path in automated
        if (names := _transition_imports(path))
    }

    assert automated, "the scan must see the automated modules"
    assert importers == {}


def test_the_scans_catch_a_planted_call_and_import(tmp_path: Path) -> None:
    source = (
        "from propulse.pipeline.submission import Submission\n"
        "from propulse.ports.applications import ApplicationTransitionRepository\n"
        "import propulse.adapters.store.transitions\n"
        "store.mark(application_id, action)\n"
        "callback = transitions.mark\n"
        "getattr(store, 'mark')(application_id, action)\n"
        "getattr(store, 'submitted')\n"
    )
    planted = tmp_path / "jobs_leak.py"
    planted.write_text(source, encoding="utf-8")

    assert sorted({line for _, line in _mark_calls(tmp_path)}) == [4, 5, 6]
    assert _transition_imports(planted) == [
        "propulse.pipeline.submission",
        "Submission",
        "ApplicationTransitionRepository",
        "propulse.adapters.store.transitions",
    ]


PREFILL = PIPELINE / "prefill.py"
"""Story 6.5's pre-fill: it fills a form and hands it over, and never changes a status."""
STATUS_WORDS = frozenset({TRANSITION_METHOD, "transition", "mark_submitted", "submitted"})


def test_the_prefill_reaches_for_no_transition_and_imports_none() -> None:
    tree = ast.parse(PREFILL.read_text(encoding="utf-8"), filename=str(PREFILL))
    reached = sorted(
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr in STATUS_WORDS
    )
    names = sorted(
        node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id in STATUS_WORDS
    )

    assert PREFILL in _python_files(PIPELINE), "the scans must see the pre-fill"
    assert reached == [] and names == []
    assert _transition_imports(PREFILL) == []
    assert all(path != PREFILL for path, _ in _mark_calls(PIPELINE))
