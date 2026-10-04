"""The backend coverage badge (story 7.5): written from a real run, checked against one in CI.

The figure is pytest-cov's branch coverage over ``propulse`` and ``companion``, the backend; the
frontend's coverage is not in it. Generate the badge from the JSON report, then commit it::

    uv run pytest --cov-report=json && uv run python scripts/coverage_badge.py

CI runs the same pytest step and, as the job's last check::

    uv run python scripts/coverage_badge.py --check

which exits 1 unless the committed badge shows exactly the whole number this run measures
(rounded half up), or when either file cannot be read. CI's figure is authoritative. A change
that moves coverage across a rounding boundary (98.49 to 98.51, say) must regenerate the badge
in the same commit, or CI fails. The badge is a self-contained flat SVG: no badge service, no
network. Its number is never written by hand; it is regenerated here and committed by Bruno
(the workflow keeps ``contents: read``).
"""

import argparse
import json
import math
import re
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
DEFAULT_REPORT: Final = ROOT / "coverage.json"
DEFAULT_BADGE: Final = ROOT / "docs" / "badges" / "coverage.svg"

EXIT_PASS: Final = 0
EXIT_FAIL: Final = 1
REGENERATE: Final = "uv run pytest --cov-report=json && uv run python scripts/coverage_badge.py"

LABEL: Final = "backend coverage"
COLOURS: Final = (
    (90.0, "#4c1"),
    (80.0, "#97ca00"),
    (70.0, "#a4a61d"),
    (60.0, "#dfb317"),
    (50.0, "#fe7d37"),
)
"""Colour by threshold, highest first; below the last one the badge is red."""
RED: Final = "#e05d44"
CHAR_WIDTH: Final = 7
PADDING: Final = 10
BADGE_PERCENT: Final = re.compile(rf"<title>{LABEL}: (?P<percent>\d{{1,3}})%</title>")


class BadgeError(Exception):
    """The coverage report or the badge could not be read."""


def measured_total(report: Path) -> float:
    """The total percentage covered in pytest-cov's JSON ``report``.

    Raises:
        BadgeError: The report cannot be read, or holds no numeric ``totals.percent_covered``
            between 0 and 100.
    """
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except OSError as err:
        raise BadgeError(f"{report} could not be read ({type(err).__name__})") from None
    except json.JSONDecodeError:
        raise BadgeError(f"{report} is not valid JSON") from None
    totals = data.get("totals") if isinstance(data, dict) else None
    percent = totals.get("percent_covered") if isinstance(totals, dict) else None
    if isinstance(percent, bool) or not isinstance(percent, int | float):
        raise BadgeError(f"{report} holds no totals.percent_covered")
    if not 0 <= percent <= 100:
        raise BadgeError(f"{report} holds an impossible total ({percent})")
    return float(percent)


def shown_percent(percent: float) -> int:
    """The whole number the badge shows for ``percent``, rounded half up."""
    return math.floor(percent + 0.5)


def colour_for(percent: int) -> str:
    """The badge colour for the shown ``percent``."""
    return next((colour for floor, colour in COLOURS if percent >= floor), RED)


def render_badge(percent: float) -> str:
    """A flat, self-contained SVG badge reading ``backend coverage | NN%``."""
    shown = shown_percent(percent)
    value = f"{shown}%"
    label_width = len(LABEL) * CHAR_WIDTH + PADDING
    value_width = len(value) * CHAR_WIDTH + PADDING
    width = label_width + value_width
    label_x = label_width * 5  # the text is drawn at ten times its size, then scaled by .1
    value_x = (label_width + value_width / 2) * 10
    colour = colour_for(shown)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="20" role="img" '
        f'aria-label="{LABEL}: {value}">\n'
        f"  <title>{LABEL}: {value}</title>\n"
        '  <linearGradient id="s" x2="0" y2="100%">\n'
        '    <stop offset="0" stop-color="#bbb" stop-opacity=".1"/>\n'
        '    <stop offset="1" stop-opacity=".1"/>\n'
        "  </linearGradient>\n"
        f'  <clipPath id="r"><rect width="{width}" height="20" rx="3" fill="#fff"/></clipPath>\n'
        '  <g clip-path="url(#r)">\n'
        f'    <rect width="{label_width}" height="20" fill="#555"/>\n'
        f'    <rect x="{label_width}" width="{value_width}" height="20" fill="{colour}"/>\n'
        f'    <rect width="{width}" height="20" fill="url(#s)"/>\n'
        "  </g>\n"
        '  <g fill="#fff" text-anchor="middle" '
        'font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="110">\n'
        f'    <text x="{label_x:g}" y="140" transform="scale(.1)">{LABEL}</text>\n'
        f'    <text x="{value_x:g}" y="140" transform="scale(.1)">{value}</text>\n'
        "  </g>\n"
        "</svg>\n"
    )


def badge_percent(badge: Path) -> int:
    """The percentage the committed ``badge`` shows.

    Raises:
        BadgeError: The badge cannot be read, or was not written by this script.
    """
    try:
        text = badge.read_text(encoding="utf-8")
    except OSError as err:
        raise BadgeError(f"{badge} could not be read ({type(err).__name__})") from None
    match = BADGE_PERCENT.search(text)
    if match is None:
        raise BadgeError(f"{badge} carries no {LABEL} figure: regenerate it with `{REGENERATE}`")
    return int(match["percent"])


def write_badge(report: Path, badge: Path, *, say: Callable[[str], None] = print) -> int:
    """Write ``badge`` from ``report``; 0 when written, 1 when either file fails."""
    try:
        percent = measured_total(report)
    except BadgeError as err:
        say(f"coverage badge: FAIL {err}")
        return EXIT_FAIL
    try:
        badge.parent.mkdir(parents=True, exist_ok=True)
        with badge.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(render_badge(percent))
    except OSError as err:
        say(f"coverage badge: FAIL {badge} could not be written ({type(err).__name__})")
        return EXIT_FAIL
    say(f"coverage badge: wrote {shown_percent(percent)}% (measured {percent:.2f}) to {badge}")
    return EXIT_PASS


def check_badge(report: Path, badge: Path, *, say: Callable[[str], None] = print) -> int:
    """Compare ``badge`` with ``report``; 0 when it shows this run's figure exactly, else 1."""
    try:
        percent = measured_total(report)
        shown = badge_percent(badge)
    except BadgeError as err:
        say(f"coverage badge: FAIL {err}")
        return EXIT_FAIL
    expected = shown_percent(percent)
    if shown != expected:
        say(
            f"coverage badge: FAIL the badge shows {shown}% but this run measured "
            f"{percent:.2f}% ({expected}%); CI's figure is authoritative: regenerate the badge "
            f"with `{REGENERATE}` and commit it"
        )
        return EXIT_FAIL
    say(f"coverage badge: pass: the badge shows {shown}%, this run measured {percent:.2f}%")
    return EXIT_PASS


def main(argv: Sequence[str] | None = None) -> int:
    """Parse the arguments, then write or check the badge."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--badge", type=Path, default=DEFAULT_BADGE)
    parser.add_argument(
        "--check", action="store_true", help="fail unless the badge shows this run's figure"
    )
    args = parser.parse_args(argv)
    action = check_badge if args.check else write_badge
    return action(args.report, args.badge)


if __name__ == "__main__":
    sys.exit(main())
