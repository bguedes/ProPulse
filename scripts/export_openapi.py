"""Export the app's OpenAPI schema to ``frontend/openapi.json``, for the frontend's types.

The running app serves no ``/openapi.json``; the schema is built here from
``create_app(...).openapi()`` with every router mounted, then written to
``frontend/openapi.json``. ``npm run gen:api`` turns it into ``frontend/src/api/schema.ts``.
Both files are committed, and a test fails when the committed schema differs from a fresh
export.

Usage::

    uv run python scripts/export_openapi.py
    cd frontend && npm run gen:api
"""

import json
import sys
from pathlib import Path
from typing import Any, Final, cast

ROOT: Final = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from propulse.api.app import create_app  # noqa: E402 - the repository root is added above
from propulse.domain.preconditions import GateReport  # noqa: E402

SCHEMA_PATH: Final = ROOT / "frontend" / "openapi.json"


class _Unused:
    """Stands in for every service: building the schema calls none of them."""


def _no_gate() -> GateReport:
    raise AssertionError("building the schema runs no check")


def build_schema() -> dict[str, Any]:
    """The app's OpenAPI schema, every router mounted."""
    unused = cast(Any, _Unused())
    app = create_app(
        _no_gate,
        cv=unused,
        offers=unused,
        scoring=unused,
        form_reader=unused,
        prefill=unused,
        prefill_states=unused,
        sent_questions=unused,
        criteria=unused,
        package=unused,
        ensemble=unused,
        ensemble_overrides=unused,
        jobs=unused,
        answers=unused,
        posting_matches=unused,
        registry_proposals=unused,
        url_proposals=unused,
        hidden_offers=unused,
        brief=unused,
        submission=unused,
        watcher=unused,
        settings=unused,
        cost=unused,
        first_run=unused,
    )
    return app.openapi()


def render(schema: dict[str, Any]) -> str:
    """The committed form of ``schema``: indented JSON, one trailing newline."""
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    """Write the schema; return the exit code."""
    SCHEMA_PATH.write_text(render(build_schema()), encoding="utf-8", newline="\n")
    print(f"wrote {SCHEMA_PATH.relative_to(ROOT).as_posix()}")  # noqa: T201 - a CLI's output
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
