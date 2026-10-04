"""Every import-linter contract rejects a real violation, on a copy of the source tree."""

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

DOMAIN = "Domain is pure"
PORTS = "Ports depend only on domain"
PIPELINE = "Pipeline and Ensemble depend only on domain, ports and observability"
OBSERVABILITY = "Observability depends only on domain and ports"
COMPOSITION_ROOT = "Only the composition root imports adapters"
LANGGRAPH = "LangGraph is contained in the Ensemble"
LANGCHAIN = "No LangChain model client anywhere"
COMPANION_ONLY = "Keyring and Playwright are companion-only"
NO_COMPANION = "ProPulse never imports the companion"
STORE_OWNS_DRIVERS = "The store owns the database drivers"
MODEL_CLIENTS = "Model clients live in the LLM adapter"
HTML_PARSING = "HTML parsing lives in the careers adapter"
TRACING = "Tracing lives in the tracing adapter"
CONTRACT_COUNT = 13
LINT_TIMEOUT_SECONDS = 120
IGNORED_SUFFIX = re.compile(r" \(\d+ ignored imports?\)$")

ENSEMBLE_WITH_LANGGRAPH = {
    "propulse/ensemble/graph.py": "import langgraph\n",
    "propulse/ensemble/__init__.py": "\nfrom propulse.ensemble import graph\n",
}


@dataclass(frozen=True)
class LintResult:
    """Outcome of one ``lint-imports`` run."""

    returncode: int
    output: str


def _lint_imports_executable() -> str:
    found = shutil.which("lint-imports", path=str(Path(sys.executable).parent))
    if found is None:
        pytest.fail(f"lint-imports is not installed next to {sys.executable}")
    return found


def _lint(tmp_path: Path, additions: dict[str, str]) -> LintResult:
    """Copy the tree into ``tmp_path``, append ``additions`` there and run ``lint-imports``."""
    shutil.copytree(REPO_ROOT / "propulse", tmp_path / "propulse")
    shutil.copytree(REPO_ROOT / "companion", tmp_path / "companion")
    shutil.copy2(REPO_ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    for relative, source in additions.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(source)

    env = {**os.environ, "PYTHONPATH": str(tmp_path), "COLUMNS": "1000"}
    completed = subprocess.run(
        [_lint_imports_executable(), "--no-cache"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=LINT_TIMEOUT_SECONDS,
    )
    return LintResult(completed.returncode, completed.stdout + completed.stderr)


def _contract_line(result: LintResult, contract: str) -> str:
    """Return ``<contract> KEPT`` or ``<contract> BROKEN``, minus any ignored-imports suffix."""
    line = next(
        (
            status
            for candidate in result.output.splitlines()
            if (status := IGNORED_SUFFIX.sub("", candidate))
            in (f"{contract} KEPT", f"{contract} BROKEN")
        ),
        None,
    )
    if line is None:
        pytest.fail(f"no status line for contract {contract!r}\n\n{result.output}")
    return line


def _is_heading(lines: list[str], index: int) -> bool:
    title = lines[index].strip()
    underline = lines[index + 1].strip() if index + 1 < len(lines) else ""
    return bool(title) and set(underline) == {"-"} and len(underline) == len(title)


def _broken_section(result: LintResult, contract: str) -> str:
    lines = result.output.splitlines()
    marker = next(
        (index for index, line in enumerate(lines) if line.strip() == "Broken contracts"),
        None,
    )
    if marker is None:
        pytest.fail(f"no 'Broken contracts' block\n\n{result.output}")
    start = next(
        (
            index
            for index in range(marker + 2, len(lines))
            if lines[index].strip() == contract and _is_heading(lines, index)
        ),
        None,
    )
    if start is None:
        pytest.fail(f"no broken section for contract {contract!r}\n\n{result.output}")
    end = next(
        (index for index in range(start + 2, len(lines)) if _is_heading(lines, index)),
        len(lines),
    )
    return "\n".join(lines[start:end])


def _assert_broken(
    result: LintResult, contract: str, importer: str, also_broken: tuple[str, ...] = ()
) -> None:
    assert result.returncode != 0, result.output
    for name in (contract, *also_broken):
        assert _contract_line(result, name) == f"{name} BROKEN", result.output
        assert f"{importer} -> " in _broken_section(result, name), result.output
    broken = 1 + len(also_broken)
    summary = f"Contracts: {CONTRACT_COUNT - broken} kept, {broken} broken."
    assert summary in result.output, result.output


def _assert_clean(result: LintResult) -> None:
    assert result.returncode == 0, result.output
    assert "BROKEN" not in result.output, result.output
    assert f"Contracts: {CONTRACT_COUNT} kept, 0 broken." in result.output, result.output


def test_clean_tree_keeps_every_contract(tmp_path: Path) -> None:
    _assert_clean(_lint(tmp_path, {}))


@pytest.mark.parametrize("statement", ["import httpx\n", "import urllib.request\n"])
def test_io_in_domain_breaks_domain_contract(tmp_path: Path, statement: str) -> None:
    result = _lint(tmp_path, {"propulse/domain/offer.py": statement})

    _assert_broken(result, DOMAIN, "propulse.domain.offer")


@pytest.mark.parametrize(
    ("path", "importer"),
    [
        ("propulse/pipeline/runner.py", "propulse.pipeline.runner"),
        ("propulse/ensemble/judge.py", "propulse.ensemble.judge"),
    ],
)
def test_io_in_pipeline_or_ensemble_breaks_pipeline_contract(
    tmp_path: Path, path: str, importer: str
) -> None:
    result = _lint(tmp_path, {path: "import httpx\n"})

    _assert_broken(result, PIPELINE, importer)


@pytest.mark.parametrize(
    "statement",
    ["import propulse.pipeline\n", "import propulse.observability\n", "import httpx\n"],
)
def test_ring_leak_in_ports_breaks_ports_contract(tmp_path: Path, statement: str) -> None:
    result = _lint(tmp_path, {"propulse/ports/leak.py": statement})

    _assert_broken(result, PORTS, "propulse.ports.leak")


@pytest.mark.parametrize(
    "statement",
    ["import propulse.config\n", "import propulse.pipeline\n", "import sqlite3\n"],
)
def test_ring_leak_in_observability_breaks_observability_contract(
    tmp_path: Path, statement: str
) -> None:
    result = _lint(tmp_path, {"propulse/observability/emitter.py": statement})

    # The pipeline and the Ensemble import observability (they emit), so a forbidden import
    # there reaches them indirectly and breaks their contract too: importing the pipeline is
    # forbidden to the Ensemble (story 4.1). sqlite3 is also a database driver, so it breaks the
    # store's contract as well.
    drivers = (STORE_OWNS_DRIVERS,) if "sqlite3" in statement else ()
    also_broken = (PIPELINE, *drivers)
    _assert_broken(result, OBSERVABILITY, "propulse.observability.emitter", also_broken)


@pytest.mark.parametrize(
    ("path", "statement", "importer"),
    [
        ("propulse/pipeline/runner.py", "import propulse.ensemble\n", "propulse.pipeline.runner"),
        ("propulse/ensemble/judge.py", "import propulse.pipeline\n", "propulse.ensemble.judge"),
    ],
)
def test_pipeline_and_ensemble_do_not_import_each_other(
    tmp_path: Path, path: str, statement: str, importer: str
) -> None:
    result = _lint(tmp_path, {path: statement})

    # The Ensemble carries LangGraph since story 4.1, so a pipeline reaching it breaks both.
    also_broken = (LANGGRAPH,) if "ensemble" in statement else ()
    _assert_broken(result, PIPELINE, importer, also_broken)


def test_intra_ring_imports_stay_allowed(tmp_path: Path) -> None:
    result = _lint(
        tmp_path,
        {
            "propulse/pipeline/stages.py": "import propulse.domain\n",
            "propulse/pipeline/runner.py": "import propulse.pipeline.stages\n",
        },
    )

    _assert_clean(result)


@pytest.mark.parametrize(
    ("path", "importer"),
    [
        ("propulse/pipeline/graph.py", "propulse.pipeline.graph"),
        ("propulse/api/graph.py", "propulse.api.graph"),
        ("propulse/adapters/llm/graph.py", "propulse.adapters.llm.graph"),
    ],
)
def test_langgraph_outside_ensemble_breaks_containment(
    tmp_path: Path, path: str, importer: str
) -> None:
    result = _lint(tmp_path, {path: "import langgraph\n"})

    _assert_broken(result, LANGGRAPH, importer)


def test_langchain_core_outside_ensemble_breaks_containment(tmp_path: Path) -> None:
    result = _lint(tmp_path, {"propulse/api/x.py": "import langchain_core\n"})

    _assert_broken(result, LANGGRAPH, "propulse.api.x")


def test_langgraph_through_ensemble_breaks_containment(tmp_path: Path) -> None:
    additions = {**ENSEMBLE_WITH_LANGGRAPH, "propulse/api/routes.py": "import propulse.ensemble\n"}

    result = _lint(tmp_path, additions)

    _assert_broken(result, LANGGRAPH, "propulse.api.routes")


def test_langgraph_home_is_the_ensemble_wired_by_main(tmp_path: Path) -> None:
    additions = {**ENSEMBLE_WITH_LANGGRAPH, "propulse/main.py": "\nimport propulse.ensemble\n"}

    _assert_clean(_lint(tmp_path, additions))


def test_main_may_import_an_ensemble_submodule_carrying_langgraph(tmp_path: Path) -> None:
    additions = {
        "propulse/ensemble/graph.py": "import langgraph\n",
        "propulse/main.py": "\nfrom propulse.ensemble.graph import build\n",
    }

    _assert_clean(_lint(tmp_path, additions))


@pytest.mark.parametrize(
    ("path", "statement", "importer"),
    [
        ("propulse/pipeline/chat.py", "import langchain\n", "propulse.pipeline.chat"),
        ("companion/model.py", "import langchain_anthropic\n", "companion.model"),
    ],
)
def test_langchain_client_breaks_langchain_contract(
    tmp_path: Path, path: str, statement: str, importer: str
) -> None:
    result = _lint(tmp_path, {path: statement})

    _assert_broken(result, LANGCHAIN, importer)


def test_adapter_import_outside_main_breaks_composition_root(tmp_path: Path) -> None:
    result = _lint(tmp_path, {"propulse/api/deps.py": "from propulse.adapters import store\n"})

    _assert_broken(result, COMPOSITION_ROOT, "propulse.api.deps")


def test_keyring_in_store_adapter_breaks_companion_only(tmp_path: Path) -> None:
    result = _lint(tmp_path, {"propulse/adapters/store/key.py": "import keyring\n"})

    _assert_broken(result, COMPANION_ONLY, "propulse.adapters.store.key")


def test_playwright_in_driver_adapter_breaks_companion_only(tmp_path: Path) -> None:
    result = _lint(tmp_path, {"propulse/adapters/driver/form.py": "import playwright\n"})

    _assert_broken(result, COMPANION_ONLY, "propulse.adapters.driver.form")


def test_propulse_importing_companion_breaks_no_companion(tmp_path: Path) -> None:
    result = _lint(tmp_path, {"propulse/adapters/driver/client.py": "import companion\n"})

    _assert_broken(result, NO_COMPANION, "propulse.adapters.driver.client")


def test_companion_may_import_keyring_and_playwright(tmp_path: Path) -> None:
    result = _lint(
        tmp_path,
        {
            "companion/custody.py": "import keyring\n",
            "companion/driver.py": "import playwright\n",
        },
    )

    _assert_clean(result)


@pytest.mark.parametrize(
    ("path", "statement", "importer"),
    [
        ("propulse/api/x.py", "import sqlalchemy\n", "propulse.api.x"),
        ("propulse/adapters/llm/cache.py", "import sqlite3\n", "propulse.adapters.llm.cache"),
        ("propulse/main.py", "\nimport sqlcipher3\n", "propulse.main"),
        ("companion/db.py", "import sqlalchemy\n", "companion.db"),
    ],
)
def test_driver_outside_the_store_breaks_store_contract(
    tmp_path: Path, path: str, statement: str, importer: str
) -> None:
    result = _lint(tmp_path, {path: statement})

    _assert_broken(result, STORE_OWNS_DRIVERS, importer)


def test_store_may_import_drivers_and_main_may_import_the_store(tmp_path: Path) -> None:
    additions = {
        "propulse/adapters/store/migrate.py": "import alembic\nimport sqlite3\n",
        "propulse/main.py": "\nfrom propulse.adapters.store import build_engine\n",
    }

    _assert_clean(_lint(tmp_path, additions))


@pytest.mark.parametrize(
    ("path", "statement", "importer", "also_broken"),
    [
        ("propulse/pipeline/x.py", "import anthropic\n", "propulse.pipeline.x", (PIPELINE,)),
        ("propulse/api/x.py", "import anthropic\n", "propulse.api.x", ()),
        ("propulse/api/x.py", "import ollama\n", "propulse.api.x", ()),
        ("propulse/adapters/store/x.py", "import httpx2\n", "propulse.adapters.store.x", ()),
        ("companion/x.py", "import anthropic\n", "companion.x", ()),
    ],
)
def test_model_client_outside_the_llm_adapter_breaks_contract_11(
    tmp_path: Path, path: str, statement: str, importer: str, also_broken: tuple[str, ...]
) -> None:
    result = _lint(tmp_path, {path: statement})

    # anthropic and ollama are also on the rings' I/O list, so the pipeline breaks its own too.
    _assert_broken(result, MODEL_CLIENTS, importer, also_broken)


def test_llm_adapter_may_import_model_clients_and_main_may_import_it(tmp_path: Path) -> None:
    additions = {
        "propulse/adapters/llm/extra.py": "import anthropic\nimport httpx2\nimport ollama\n",
        "propulse/main.py": "\nfrom propulse.adapters.llm import extra\n",
    }

    _assert_clean(_lint(tmp_path, additions))


@pytest.mark.parametrize(
    ("path", "importer"),
    [
        ("propulse/adapters/careers/postings.py", "propulse.adapters.careers.postings"),
        ("propulse/api/x.py", "propulse.api.x"),
        ("companion/x.py", "companion.x"),
    ],
)
def test_html_parsing_outside_html_text_breaks_its_contract(
    tmp_path: Path, path: str, importer: str
) -> None:
    result = _lint(tmp_path, {path: "\nfrom html.parser import HTMLParser\n"})

    _assert_broken(result, HTML_PARSING, importer)


def test_html_text_may_parse_html_and_the_root_may_import_the_careers_adapter(
    tmp_path: Path,
) -> None:
    additions = {"propulse/adapters/careers/html_text.py": "\nimport html.parser\n"}

    _assert_clean(_lint(tmp_path, additions))


@pytest.mark.parametrize(
    ("path", "statement", "importer", "also_broken"),
    [
        ("propulse/adapters/llm/trace.py", "import langsmith\n", "propulse.adapters.llm.trace", ()),
        ("propulse/api/x.py", "import opentelemetry.trace\n", "propulse.api.x", ()),
        ("companion/x.py", "import langsmith\n", "companion.x", ()),
        ("propulse/pipeline/x.py", "import langsmith\n", "propulse.pipeline.x", (PIPELINE,)),
    ],
)
def test_a_tracing_sdk_outside_the_tracing_adapter_breaks_its_contract(
    tmp_path: Path, path: str, statement: str, importer: str, also_broken: tuple[str, ...]
) -> None:
    result = _lint(tmp_path, {path: statement})

    # langsmith and opentelemetry are also on the rings' I/O list (story 4.8).
    _assert_broken(result, TRACING, importer, also_broken)


def test_the_tracing_adapter_may_import_the_sdks_and_main_may_import_it(tmp_path: Path) -> None:
    additions = {
        "propulse/adapters/tracing/extra.py": "import langsmith\nimport opentelemetry.trace\n",
        "propulse/main.py": "\nfrom propulse.adapters.tracing import extra\n",
    }

    _assert_clean(_lint(tmp_path, additions))


def test_the_composition_root_wires_the_ensemble_carrying_langgraph(tmp_path: Path) -> None:
    # Story 4.1: propulse.composition builds the Ensemble, so it is exempt beside main.
    additions = {"propulse/composition.py": "\nfrom propulse.ensemble.graph import build_graph\n"}

    _assert_clean(_lint(tmp_path, additions))


def test_a_langchain_model_client_in_the_ensemble_breaks_the_langchain_contract(
    tmp_path: Path,
) -> None:
    result = _lint(tmp_path, {"propulse/ensemble/chat.py": "import langchain_openai\n"})

    _assert_broken(result, LANGCHAIN, "propulse.ensemble.chat")
