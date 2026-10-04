"""The coverage badge script (story 7.5): generation from a report, and the drift check."""

import importlib.util
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = REPO_ROOT / "scripts" / "coverage_badge.py"
COMMITTED_BADGE = REPO_ROOT / "docs" / "badges" / "coverage.svg"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

TITLE = "<title>backend coverage: {}%</title>"
REGENERATE = "`uv run pytest --cov-report=json && uv run python scripts/coverage_badge.py`"
STEP_START = re.compile(r"^      - ")
JOB_HEADER = re.compile(r"^  (?P<name>[\w-]+):\s*$")
PERMISSIONS = re.compile(r"^(?P<indent>\s*)permissions:\s*(?P<inline>.*)$")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("coverage_badge", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


badge_script = _load()


def _report(tmp_path: Path, percent: object) -> Path:
    """A sample pytest-cov JSON report with ``percent`` as its total."""
    path = tmp_path / "coverage.json"
    path.write_text(
        json.dumps({"meta": {"format": 3}, "files": {}, "totals": {"percent_covered": percent}}),
        encoding="utf-8",
    )
    return path


def _lines() -> tuple[list[str], Callable[[str], None]]:
    said: list[str] = []
    return said, said.append


def test_a_badge_is_written_from_the_report(tmp_path: Path) -> None:
    report = _report(tmp_path, 91.37)
    badge = tmp_path / "badges" / "coverage.svg"
    said, say = _lines()

    assert badge_script.write_badge(report, badge, say=say) == 0

    text = badge.read_bytes().decode("utf-8")
    assert text.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert TITLE.format(91) in text
    assert ">backend coverage</text>" in text
    assert "\r\n" not in text
    assert "http" not in text.replace("http://www.w3.org/2000/svg", "")  # no external service
    assert "#4c1" in text
    assert said == [f"coverage badge: wrote 91% (measured 91.37) to {badge}"]


def test_a_badge_that_cannot_be_written_fails_with_the_fail_line(tmp_path: Path) -> None:
    (tmp_path / "taken").write_text("a file, not a folder", encoding="utf-8")
    badge = tmp_path / "taken" / "coverage.svg"
    said, say = _lines()

    assert badge_script.write_badge(_report(tmp_path, 91.0), badge, say=say) == 1
    assert len(said) == 1
    assert said[0].startswith(f"coverage badge: FAIL {badge} could not be written (")


@pytest.mark.parametrize(
    ("percent", "colour"),
    [
        (95.0, "#4c1"),
        (85.0, "#97ca00"),
        (75.0, "#a4a61d"),
        (65.0, "#dfb317"),
        (55.0, "#fe7d37"),
        (12.0, "#e05d44"),
    ],
)
def test_the_colour_follows_the_thresholds(percent: float, colour: str) -> None:
    assert f'fill="{colour}"' in badge_script.render_badge(percent)


@pytest.mark.parametrize(("percent", "shown"), [(89.5, 90), (89.49, 89), (0.0, 0), (100.0, 100)])
def test_the_shown_number_rounds_half_up(percent: float, shown: int) -> None:
    assert badge_script.shown_percent(percent) == shown
    assert TITLE.format(shown) in badge_script.render_badge(percent)


def test_the_check_passes_on_a_badge_from_the_same_run(tmp_path: Path) -> None:
    report = _report(tmp_path, 91.37)
    badge = tmp_path / "coverage.svg"
    badge_script.write_badge(report, badge, say=lambda _: None)
    said, say = _lines()

    assert badge_script.check_badge(report, badge, say=say) == 0
    assert said == ["coverage badge: pass: the badge shows 91%, this run measured 91.37%"]


@pytest.mark.parametrize("measured", [90.5, 91.0, 91.49])
def test_the_check_passes_only_on_the_runs_own_whole_number(
    tmp_path: Path, measured: float
) -> None:
    badge = tmp_path / "coverage.svg"
    badge.write_text(badge_script.render_badge(91.0), encoding="utf-8")

    assert badge_script.check_badge(_report(tmp_path, measured), badge, say=lambda _: None) == 0


@pytest.mark.parametrize(("measured", "expected"), [(90.49, 90), (91.5, 92)])
def test_a_badge_across_a_rounding_boundary_fails(
    tmp_path: Path, measured: float, expected: int
) -> None:
    badge = tmp_path / "coverage.svg"
    badge.write_text(badge_script.render_badge(91.0), encoding="utf-8")
    said, say = _lines()

    assert badge_script.check_badge(_report(tmp_path, measured), badge, say=say) == 1
    assert said == [
        f"coverage badge: FAIL the badge shows 91% but this run measured {measured:.2f}% "
        f"({expected}%); CI's figure is authoritative: regenerate the badge with "
        f"{REGENERATE} and commit it"
    ]


@pytest.mark.parametrize("edited", [90, 92])
def test_a_badge_one_point_off_fails_the_check(tmp_path: Path, edited: int) -> None:
    report = _report(tmp_path, 91.0)
    badge = tmp_path / "coverage.svg"
    badge.write_text(
        badge_script.render_badge(91.0).replace(TITLE.format(91), TITLE.format(edited)),
        encoding="utf-8",
    )
    said, say = _lines()

    assert badge_script.check_badge(report, badge, say=say) == 1
    assert said[0].startswith(f"coverage badge: FAIL the badge shows {edited}% but this run")
    assert "measured 91.00% (91%)" in said[0]
    assert REGENERATE in said[0]


def test_the_check_fails_on_a_missing_badge(tmp_path: Path) -> None:
    said, say = _lines()

    code = badge_script.check_badge(_report(tmp_path, 91.0), tmp_path / "none.svg", say=say)

    assert code == 1
    assert "could not be read" in said[0]


@pytest.mark.parametrize("content", ["<svg/>", "<title>coverage: 91%</title>"])
def test_the_check_fails_on_a_badge_without_a_backend_figure(tmp_path: Path, content: str) -> None:
    badge = tmp_path / "coverage.svg"
    badge.write_text(content, encoding="utf-8")
    said, say = _lines()

    assert badge_script.check_badge(_report(tmp_path, 91.0), badge, say=say) == 1
    assert "carries no backend coverage figure" in said[0]
    assert REGENERATE in said[0]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("not json", "is not valid JSON"),
        ("[]", "holds no totals.percent_covered"),
        ('{"totals": {}}', "holds no totals.percent_covered"),
    ],
)
def test_an_unreadable_report_fails_both_modes(tmp_path: Path, content: str, reason: str) -> None:
    report = tmp_path / "coverage.json"
    report.write_text(content, encoding="utf-8")
    badge = tmp_path / "coverage.svg"
    said, say = _lines()

    assert badge_script.write_badge(report, badge, say=say) == 1
    assert not badge.exists()
    badge.write_text(badge_script.render_badge(91.0), encoding="utf-8")
    assert badge_script.check_badge(report, badge, say=say) == 1
    assert said == [f"coverage badge: FAIL {report} {reason}"] * 2


@pytest.mark.parametrize(
    ("percent", "reason"),
    [
        (True, "holds no totals.percent_covered"),
        ("91", "holds no totals.percent_covered"),
        (None, "holds no totals.percent_covered"),
        (-1, "holds an impossible total (-1)"),
        (101, "holds an impossible total (101)"),
    ],
)
def test_a_report_with_an_impossible_total_is_refused(
    tmp_path: Path, percent: object, reason: str
) -> None:
    report = _report(tmp_path, percent)
    said, say = _lines()

    assert badge_script.write_badge(report, tmp_path / "b.svg", say=say) == 1
    assert said == [f"coverage badge: FAIL {report} {reason}"]


def test_a_missing_report_is_named(tmp_path: Path) -> None:
    said, say = _lines()

    assert badge_script.check_badge(tmp_path / "no.json", COMMITTED_BADGE, say=say) == 1
    assert "no.json could not be read" in said[0]


def test_main_writes_then_checks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = _report(tmp_path, 84.2)
    badge = tmp_path / "coverage.svg"

    assert badge_script.main(["--report", str(report), "--badge", str(badge)]) == 0
    assert badge_script.main(["--report", str(report), "--badge", str(badge), "--check"]) == 0
    assert "coverage badge: pass" in capsys.readouterr().out


def test_the_committed_badge_was_written_by_the_script() -> None:
    shown = badge_script.badge_percent(COMMITTED_BADGE)

    assert COMMITTED_BADGE.read_text(encoding="utf-8") == badge_script.render_badge(float(shown))


def _jobs(workflow: str) -> dict[str, list[str]]:
    """Each job of ``workflow`` with its steps, each step as one block of text."""
    lines = workflow.splitlines()
    jobs: dict[str, list[str]] = {}
    steps: list[str] | None = None
    for line in lines[lines.index("jobs:") + 1 :]:
        header = JOB_HEADER.match(line)
        if header is not None:
            steps = jobs.setdefault(header["name"], [])
        elif steps is not None and STEP_START.match(line):
            steps.append(line)
        elif steps and (line.startswith("        ") or not line.strip()):
            steps[-1] += "\n" + line
    return jobs


def _permission_values(workflow: str) -> list[str]:
    """Every ``permissions`` value in ``workflow``, inline or as an indented block."""
    lines = workflow.splitlines()
    values = []
    for index, line in enumerate(lines):
        match = PERMISSIONS.match(line)
        if match is None:
            continue
        values.append(match["inline"])
        indent = len(match["indent"])
        for nested in lines[index + 1 :]:
            if nested.strip() and len(nested) - len(nested.lstrip()) <= indent:
                break
            if nested.strip():
                values.append(nested.strip())
    return values


def test_the_badge_check_is_the_last_unconditional_step_of_the_pytest_job() -> None:
    jobs = _jobs(WORKFLOW.read_text(encoding="utf-8"))
    (job,) = [
        steps
        for steps in jobs.values()
        if any("uv run --locked pytest --cov-report=json" in step for step in steps)
    ]

    last = job[-1]
    assert "run: uv run --locked python scripts/coverage_badge.py --check" in last
    assert re.search(r"^\s+if:", last, re.MULTILINE) is None
    assert "continue-on-error" not in last
    assert sum("coverage_badge.py" in step for steps in jobs.values() for step in steps) == 1


def test_the_workflow_never_asks_for_write_permission() -> None:
    values = _permission_values(WORKFLOW.read_text(encoding="utf-8"))

    assert "contents: read" in values
    assert all("write" not in value for value in values)


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("permissions: write-all\n", ["write-all"]),
        (
            "jobs:\n  a:\n    permissions:\n      contents: write\n    steps:\n",
            ["", "contents: write"],
        ),
    ],
)
def test_the_permissions_reader_sees_inline_and_job_level_grants(
    text: str, values: list[str]
) -> None:
    assert _permission_values(text) == values


def test_the_json_report_is_never_committed() -> None:
    ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    assert "coverage.json" in ignored
