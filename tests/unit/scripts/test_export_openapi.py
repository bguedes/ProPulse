"""The committed OpenAPI schema is the app's: a route shape changed without an export fails."""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

from propulse.api.app import create_app
from propulse.domain.preconditions import GateReport

ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = ROOT / "scripts" / "export_openapi.py"
COMMITTED = ROOT / "frontend" / "openapi.json"
SCHEMA_TS = ROOT / "frontend" / "src" / "api" / "schema.ts"
REMEDY = (
    "frontend/openapi.json is stale: run `uv run python scripts/export_openapi.py`, then "
    "`npm run gen:api` in frontend/, and commit both files"
)


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_openapi", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_committed_schema_matches_a_fresh_export() -> None:
    fresh = _script().build_schema()

    assert json.loads(COMMITTED.read_text(encoding="utf-8")) == fresh, REMEDY


def test_the_export_writes_the_committed_form(tmp_path: Path) -> None:
    script = _script()
    rendered = script.render(script.build_schema())

    assert rendered.endswith("}\n")
    assert json.loads(rendered) == script.build_schema()


def test_the_export_covers_every_route_of_a_fully_wired_app() -> None:
    schema = _script().build_schema()

    assert "/api/settings/ui" in schema["paths"]
    assert "/api/offers" in schema["paths"]
    assert "/api/watcher" in schema["paths"]
    assert "/api/offers/{ref}/ensemble" in schema["paths"]  # ensemble=unused
    assert "/api/offers/{ref}/ensemble/latest" in schema["paths"]


def test_the_generated_types_name_every_component_schema() -> None:
    schemas = json.loads(COMMITTED.read_text(encoding="utf-8"))["components"]["schemas"]
    generated = SCHEMA_TS.read_text(encoding="utf-8")

    for name in schemas:
        assert f"        {name}: " in generated, f"{name} is missing: run `npm run gen:api`"
    assert '"/api/settings/ui": {' in generated


def test_the_running_app_still_serves_no_schema() -> None:
    def gate() -> GateReport:
        raise AssertionError("not reached")

    assert create_app(gate).openapi_url is None
