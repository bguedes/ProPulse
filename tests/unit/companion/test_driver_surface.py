"""Submitting is absent, not guarded: the driver's surface and source, inspected (AD-30, story 6.1).

The interface test pins the public operations of the driver, the port, the container client and
the protocol to ``read_form`` and ``fill_form``. The source scan walks every call, attribute,
name and string of ``companion/driver/`` with ``ast`` and fails on any Playwright API that
clicks, presses keys, dispatches events or runs page script, on ``check``/``uncheck``/
``set_checked`` outside the one audited choice helper, on dynamic attribute access, and on any
``headless`` but the literal ``False`` at the single launch site, which also pins
``chromium_sandbox=True``. The only page events the driver listens to are the passive
``request``, ``framenavigated`` and ``popup``. The one ``route`` is the job-board block (story 6.2):
installed once, in ``_operate``, with the job-board predicate and the abort handler, and named
nowhere else. With the browser witness in
``tests/integration/test_form_driver_browser.py``, this is the CI gate of "ProPulse has no
operation that submits an application" (``docs/claims.md``).
"""

import ast
import inspect
import re
from pathlib import Path
from typing import Final

import pytest

import companion.driver as driver_package
from companion.driver import FormDriver
from companion.protocol import OPERATIONS
from propulse.adapters.driver import CompanionFormDriver
from propulse.config.settings import Settings
from propulse.pipeline.form_driving import FormDriving
from propulse.ports.form_driver import FormDriverPort

REPO_ROOT: Final = Path(__file__).resolve().parents[3]
DRIVER_DIR: Final = REPO_ROOT / "companion" / "driver"
TWO_OPERATIONS: Final = {"read_form", "fill_form"}
BANNED: Final = frozenset(
    {
        "submit",
        "click",
        "tap",
        "dblclick",
        "press",
        "press_sequentially",
        "type",
        "keyboard",
        "mouse",
        "touchscreen",
        "dispatch_event",
        "evaluate",
        "evaluate_handle",
        "add_init_script",
        "add_script_tag",
        "expose_function",
        "expose_binding",
        "requestSubmit",
        "route",
        "launch_persistent_context",
        "storage_state",
        "user_data_dir",
        "record_har_path",
        "tracing",
        "focus",
        "hover",
        "drag_to",
        "select_text",
        "evaluate_all",
        "eval_on_selector",
        "eval_on_selector_all",
        "wait_for_function",
        "add_locator_handler",
        "set_content",
        "blur",
        "clear",
        "dispatchEvent",
    }
)
"""Never an attribute or a name in the driver; ``route`` and the profile options included."""
DYNAMIC: Final = frozenset(
    {"getattr", "setattr", "delattr", "eval", "exec", "compile", "__import__", "vars"}
)
"""No attribute is reached by a string, so a banned call cannot hide in one (builtins)."""
DYNAMIC_ATTRIBUTES: Final = frozenset({"attrgetter", "methodcaller", "import_module", "__dict__"})
BANNED_IN_STRINGS: Final = re.compile(
    r"\b(?:click|tap|dblclick|press|press_sequentially|keyboard|mouse|touchscreen|"
    r"dispatch_event|dispatchEvent|evaluate|evaluate_handle|add_init_script|add_script_tag|"
    r"expose_function|expose_binding|requestSubmit|javascript)\b|form\.submit|submit\(",
    re.IGNORECASE,
)
"""Strings may name ``submit`` and ``type`` (DOM vocabulary: ``input[type=submit]``), no code."""
OBSERVED_EVENTS: Final = frozenset({"request", "framenavigated", "popup"})
"""The only page events the driver may listen to: passive observation, no interception."""
ROUTE_SITE: Final = ("_driver.py", "_operate", ["is_job_board_url", "abort_job_board"])
"""The one ``route``: job-board hosts aborted, for the window's whole life (story 6.2)."""
CHOICE_CALLS: Final = frozenset({"check", "uncheck", "set_checked"})
CHOICE_HELPER: Final = "_set_choice"


def _public(names: list[str]) -> set[str]:
    return {name for name in names if not name.startswith("_")}


def _sources() -> list[Path]:
    paths = sorted(DRIVER_DIR.glob("*.py"))
    assert len(paths) >= 5  # the scan is not vacuous
    return paths


def _docstrings(tree: ast.AST) -> set[int]:
    """The ids of the string constants that are docstrings (modules, classes, functions)."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                found.add(id(body[0].value))
        # A bare string under an assignment documents it, as attribute docstrings do.
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            found.add(id(node.value))
    return found


def _enclosing_functions(tree: ast.AST) -> dict[int, str]:
    """For every node, the name of the innermost function that contains it."""
    owner: dict[int, str] = {}

    def visit(node: ast.AST, name: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, ast.FunctionDef) else name
            owner[id(child)] = inner
            visit(child, inner)

    visit(tree, "<module>")
    return owner


# --------------------------------------------------------------------------- the interface


def test_the_driver_exposes_exactly_read_form_and_fill_form() -> None:
    members = _public([name for name, _ in inspect.getmembers(FormDriver)])

    assert members == TWO_OPERATIONS


@pytest.mark.parametrize("surface", [FormDriverPort, CompanionFormDriver, FormDriving])
def test_the_port_the_client_and_the_service_expose_exactly_the_two_operations(
    surface: type,
) -> None:
    assert _public([name for name, _ in inspect.getmembers(surface)]) == TWO_OPERATIONS


def test_the_protocol_serves_status_and_exactly_the_two_operations() -> None:
    assert set(OPERATIONS) - {"status"} == TWO_OPERATIONS


def test_the_package_exports_only_the_driver_and_its_constructor_seams() -> None:
    assert set(driver_package.__all__) == {
        "FormDriver",
        "EMPLOYER_ATS",
        "REFUSE_ALL",
        "HostPolicy",
        "BrowserLauncher",
        "DriverStop",
        "visible_launcher",
        "CHANNELS",
    }
    assert _public(dir(driver_package)) - {"annotations"} <= set(driver_package.__all__) | {
        name for name in dir(driver_package) if inspect.ismodule(getattr(driver_package, name))
    }


@pytest.mark.parametrize(
    ("operation", "parameter"), [("read_form", "request"), ("fill_form", "plan")]
)
@pytest.mark.parametrize("surface", [FormDriver, FormDriverPort, CompanionFormDriver])
def test_no_driver_signature_takes_anything_beyond_the_request_or_plan(
    surface: type, operation: str, parameter: str
) -> None:
    signature = inspect.signature(getattr(surface, operation))

    assert list(signature.parameters) == ["self", parameter]


def test_the_driver_constructor_takes_only_seams_that_cannot_submit() -> None:
    parameters = list(inspect.signature(FormDriver).parameters)

    assert parameters == [
        "policy",
        "launcher",
        "stop",
        "upload_root",
        "floor",
        "deadline_seconds",
        "clock",
        "poll_seconds",
    ]


def test_no_setting_name_enables_submitting_clicking_or_headless() -> None:
    names = " ".join(Settings.model_fields).lower()

    for word in ("submit", "headless", "click"):
        assert word not in names


def test_no_environment_variable_or_config_key_enables_submitting_clicking_or_headless() -> None:
    pattern = re.compile(r"PROPULSE_\w*(?:SUBMIT|HEADLESS|CLICK)\w*")
    roots = [REPO_ROOT / "companion", REPO_ROOT / "propulse", REPO_ROOT / "config"]
    files = [path for root in roots for path in root.rglob("*") if path.suffix in {".py", ".toml"}]
    found = {
        match.group(0)
        for path in files
        for match in pattern.finditer(path.read_text(encoding="utf-8"))
    }
    assert files
    assert found == set()


# --------------------------------------------------------------------------- the source


def _route_sites() -> list[tuple[str, str, list[str], int]]:
    """Every ``.route`` attribute in the driver: module, function, call arguments, line."""
    sites = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = _enclosing_functions(tree)
        calls = {
            id(node.func): node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "route":
                call = calls.get(id(node))
                names = [] if call is None else [getattr(arg, "id", "?") for arg in call.args]
                sites.append((path.name, owner[id(node)], names, node.lineno))
    return sites


def test_the_one_route_is_pinned_to_the_job_board_predicate() -> None:
    from companion.driver._watch import JobBoardBlock, is_job_board_url  # noqa: PLC0415

    assert [(module, function, names) for module, function, names, _ in _route_sites()] == [
        ROUTE_SITE
    ]
    assert is_job_board_url("https://www.linkedin.com/jobs/view/1")
    assert is_job_board_url("https://uk.indeed.com/x")
    assert not is_job_board_url("https://boards.greenhouse.io/acme/jobs/1")
    assert not is_job_board_url("https://127.0.0.1:8765/application.html")
    assert not is_job_board_url("about:blank")

    class Blocked:
        def __init__(self, navigation: bool) -> None:
            self.aborted: list[str] = []
            main = type("Main", (), {"parent_frame": None})()
            self.request = type(
                "Req",
                (),
                {
                    "url": "https://www.linkedin.com/jobs/view/1",
                    "frame": main,
                    "is_navigation_request": lambda _self: navigation,
                },
            )()

        def abort(self, code: str) -> None:
            self.aborted.append(code)

    abort_job_board = JobBoardBlock()
    script, navigation = Blocked(navigation=False), Blocked(navigation=True)
    abort_job_board(script)  # type: ignore[arg-type]
    abort_job_board(navigation)  # type: ignore[arg-type]
    # Aborted, never continued or fulfilled; only the navigation is remembered.
    assert script.aborted == navigation.aborted == ["blockedbyclient"]
    assert abort_job_board.navigations == ["https://www.linkedin.com/jobs/view/1"]


def test_no_banned_api_is_named_anywhere_in_the_driver() -> None:
    offences = []
    allowed_route = {(site[0], site[3]) for site in _route_sites() if site[:3] == ROUTE_SITE}
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstrings(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and (path.name, node.lineno) in allowed_route:
                continue
            if isinstance(node, ast.Attribute) and node.attr in BANNED | DYNAMIC_ATTRIBUTES:
                offences.append(f"{path.name}:{node.lineno} .{node.attr}")
            elif isinstance(node, ast.Name) and node.id in BANNED | DYNAMIC:
                offences.append(f"{path.name}:{node.lineno} {node.id}")
            elif isinstance(node, ast.FunctionDef | ast.arg) and (
                getattr(node, "name", None) in BANNED or getattr(node, "arg", None) in BANNED
            ):
                offences.append(f"{path.name}:{node.lineno} definition")
            elif isinstance(node, ast.alias) and node.name.split(".")[-1] in (
                BANNED | DYNAMIC | DYNAMIC_ATTRIBUTES
            ):
                offences.append(f"{path.name} import {node.name}")
            elif (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and BANNED_IN_STRINGS.search(node.value)
            ):
                offences.append(f"{path.name}:{node.lineno} string {node.value!r}")

    assert offences == []


def test_check_uncheck_and_set_checked_occur_only_inside_the_choice_helper() -> None:
    sites = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = _enclosing_functions(tree)
        for node in ast.walk(tree):
            name = node.attr if isinstance(node, ast.Attribute) else None
            name = node.id if isinstance(node, ast.Name) else name
            if name in CHOICE_CALLS:
                sites.append((path.name, owner[id(node)], name))

    assert sites == [("_fill.py", CHOICE_HELPER, "set_checked")]


def test_headless_occurs_only_as_the_literal_false_at_the_single_launch_site() -> None:
    keywords = []
    launches = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstrings(tree)
        owner = _enclosing_functions(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg in {"headless", "chromium_sandbox"}:
                keywords.append((path.name, owner[id(node)], node.arg, node.value))
            if isinstance(node, ast.Attribute) and node.attr == "launch":
                launches.append((path.name, owner[id(node)]))
            if isinstance(node, ast.Name | ast.arg) and "headless" in (
                getattr(node, "id", "") + getattr(node, "arg", "")
            ):
                pytest.fail(f"{path.name}:{node.lineno} names headless")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and "headless" in node.value.lower()
            ):
                pytest.fail(f"{path.name}:{node.lineno} spells headless in a string")

    assert [(module, function, name) for module, function, name, _ in keywords] == [
        ("_launch.py", "_visible_browser", "headless"),
        ("_launch.py", "_visible_browser", "chromium_sandbox"),
    ]
    values = {name: value for _, _, name, value in keywords}
    assert isinstance(values["headless"], ast.Constant) and values["headless"].value is False
    assert isinstance(values["chromium_sandbox"], ast.Constant)
    assert values["chromium_sandbox"].value is True
    assert launches == [("_launch.py", "_visible_browser")]


def test_the_driver_listens_only_to_passive_page_events() -> None:
    events = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"on", "once", "add_listener", "expect_event"}
            ):
                first = node.args[0] if node.args else None
                assert isinstance(first, ast.Constant), f"{path.name}:{node.lineno}"
                events.append(first.value)

    assert set(events) == OBSERVED_EVENTS


def test_the_driver_itself_writes_no_file_and_asks_for_no_persistent_profile() -> None:
    # Playwright's own temporary profile exists on disk while the window is open and is removed
    # when the browser closes; the driver's code writes nothing and opens no persistent context.
    writes = re.compile(r"\b(?:open|write_text|write_bytes|mkdir|unlink|rmtree|NamedTemporary)\b")
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = node.attr if isinstance(node, ast.Attribute) else None
            name = node.id if isinstance(node, ast.Name) else name
            assert name is None or not writes.fullmatch(name), f"{path.name}: {name}"
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "new_context":
                assert node.args == []  # fresh and non-persistent: downloads refused, nothing else
                assert [(k.arg, getattr(k.value, "value", None)) for k in node.keywords] == [
                    ("accept_downloads", False)
                ]


def test_the_test_only_loopback_policy_is_not_importable_from_the_companion() -> None:
    companion_sources = (REPO_ROOT / "companion").rglob("*.py")
    for path in companion_sources:
        text = path.read_text(encoding="utf-8")
        assert "admit_loopback" not in text, path
        assert "tests." not in text and "from tests" not in text, path


def test_the_scan_catches_a_planted_click() -> None:
    tree = ast.parse("page.locator('button').click()\nx = getattr(page, 'tap')\n")
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}

    assert attributes & BANNED == {"click"}
    assert names & DYNAMIC == {"getattr"}
    assert BANNED_IN_STRINGS.search("form.submit()")
    assert BANNED_IN_STRINGS.search("el => el.click()")
    assert not BANNED_IN_STRINGS.search("input[type=submit]")
