"""The pre-application gate page: a server-rendered Python string, no template engine.

Every value that reaches the page is HTML-escaped. The page carries no JavaScript and loads no
external asset; its only style is inline. Reloading it re-runs the checks, except the
keychain's, which only a restart re-runs.

Both the ready and the blocked page list the roles that leave the machine (story 2.12), each as
``ROLE → provider · model`` (plus `` (fallback)``) followed by its data-policy note.
"""

from html import escape
from typing import Final

from propulse.domain.llm import HostedRoute
from propulse.domain.preconditions import CheckOutcome, CheckResult, GateReport, Precondition

READY_TITLE: Final = "ProPulse is ready"
BLOCKED_TITLE: Final = "ProPulse cannot start yet"
RELOAD_NOTE: Final = "Reloading this page runs the checks again."
RESTART_NOTE: Final = (
    "The keychain is checked only when ProPulse starts: once it is fixed, restart ProPulse with "
    "`uv run python -m companion start`."
)
NO_REMEDY: Final = "-"
HOSTED_TITLE: Final = "Roles that leave the machine"
NO_HOSTED: Final = "none — everything runs locally"
FALLBACK_SUFFIX: Final = " (fallback)"

_STYLE: Final = (
    "body{font-family:system-ui,sans-serif;margin:2rem auto;max-width:60rem;padding:0 1rem;"
    "color:#1b1b1b;background:#fff}"
    "table{border-collapse:collapse;width:100%}"
    "th,td{border:1px solid #ccc;padding:.5rem;text-align:left;vertical-align:top}"
    "td{overflow-wrap:anywhere}"
    "@media (prefers-color-scheme:dark){body{color:#eee;background:#161616}"
    "th,td{border-color:#444}}"
)


def _document(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}</body></html>\n"
    )


def _row(result: CheckResult) -> str:
    cells = (
        result.precondition.value,
        result.outcome.value,
        result.resolved,
        NO_REMEDY if result.remedy is None else result.remedy,
    )
    return "<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in cells) + "</tr>"


def _route(route: HostedRoute) -> str:
    suffix = FALLBACK_SUFFIX if route.fallback else ""
    line = f"{route.role.value} → {route.provider_label} · {route.model}{suffix}"
    return f"<li><strong>{escape(line)}</strong> — {escape(route.data_policy)}</li>"


def _hosted_section(routes: tuple[HostedRoute, ...]) -> str:
    """The roles that leave the machine, or the line saying none does."""
    heading = f"<h2>{escape(HOSTED_TITLE)}</h2>"
    if not routes:
        return f"{heading}<p>{escape(NO_HOSTED)}</p>"
    return f"{heading}<ul>{''.join(_route(route) for route in routes)}</ul>"


def render_gate_page(report: GateReport) -> str:
    """Render the page for ``report``: ready when green, otherwise one row per check.

    Args:
        report: The latest gate report.

    Returns:
        A complete HTML document.
    """
    if report.green:
        ready = "<p>Every first-run check passed.</p>"
        return _document(READY_TITLE, ready + _hosted_section(report.hosted))
    rows = "".join(_row(result) for result in report.results)
    table = (
        "<table><thead><tr><th>Check</th><th>Outcome</th><th>Resolved value</th>"
        f"<th>Remedy</th></tr></thead><tbody>{rows}</tbody></table>"
    )
    note = RESTART_NOTE if _keychain_failed(report) else RELOAD_NOTE
    hosted = _hosted_section(report.hosted)
    return _document(BLOCKED_TITLE, f"{table}<p>{escape(note)}</p>{hosted}")


def _keychain_failed(report: GateReport) -> bool:
    return any(
        result.precondition is Precondition.KEYCHAIN and result.outcome is CheckOutcome.FAIL
        for result in report.results
    )
