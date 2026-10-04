"""The package tree matches the spine's namespace map, and the contracts cover it."""

import importlib
import pkgutil
import tomllib
from pathlib import Path
from typing import Any

import pytest

import propulse

REPO_ROOT = Path(__file__).resolve().parents[2]

RINGS = (
    "domain",
    "ports",
    "pipeline",
    "ensemble",
    "adapters",
    "api",
    "observability",
    "config",
)
ADAPTERS = ("mailbox", "llm", "store", "export", "render", "driver", "careers", "tracing")
ADAPTER_MODULES = ("scheduler",)  # the Watcher's schedule (story 2.3): one module, no package
NAMESPACE_MAP = (
    *(f"propulse.{ring}" for ring in RINGS),
    *(f"propulse.adapters.{adapter}" for adapter in ADAPTERS),
    "companion",
)

IO = frozenset(
    {
        "httpx",
        "requests",
        "aiohttp",
        "socket",
        "urllib",
        "http",
        "ftplib",
        "subprocess",
        "imaplib",
        "smtplib",
        "sqlcipher3",
        "sqlite3",
        "sqlalchemy",
        "alembic",
        "ollama",
        "anthropic",
        "openai",
        "keyring",
        "playwright",
        "fastapi",
        "starlette",
        "uvicorn",
        "sse_starlette",
        "apscheduler",
        "docx",
        "pypdf",
        "reportlab",
        "weasyprint",
        "langsmith",
        "opentelemetry",
    }
)
RING_CONTRACTS = (
    "Domain is pure",
    "Ports depend only on domain",
    "Pipeline and Ensemble depend only on domain, ports and observability",
    "Observability depends only on domain and ports",
)
PROJECT_ROOTS = frozenset({"propulse", "companion"})
DB_DRIVERS = frozenset({"sqlalchemy", "sqlcipher3", "sqlite3", "alembic"})
STORE_CONTRACT = "The store owns the database drivers"
MODEL_CLIENTS_CONTRACT = "Model clients live in the LLM adapter"
MODEL_CLIENTS = frozenset({"ollama", "anthropic", "httpx2"})
TRACING_CONTRACT = "Tracing lives in the tracing adapter"
TRACING_SDKS = frozenset({"langsmith", "opentelemetry"})
CONTRACT_COUNT = 13


def _contracts() -> list[dict[str, Any]]:
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        config = tomllib.load(handle)
    contracts: list[dict[str, Any]] = config["tool"]["importlinter"]["contracts"]
    return contracts


def _contract(name: str) -> dict[str, Any]:
    matches = [contract for contract in _contracts() if contract["name"] == name]
    assert len(matches) == 1, f"expected one contract named {name!r}, found {len(matches)}"
    return matches[0]


@pytest.mark.parametrize("module_name", NAMESPACE_MAP)
def test_namespace_package_exists_imports_and_is_documented(module_name: str) -> None:
    module = importlib.import_module(module_name)

    assert module.__file__ is not None
    assert Path(module.__file__).name == "__init__.py"
    assert module.__doc__ is not None
    assert module.__doc__.strip()


def test_composition_root_exists() -> None:
    main = importlib.import_module("propulse.main")

    assert (REPO_ROOT / "propulse" / "main.py").is_file()
    assert main.__doc__ is not None
    assert main.__doc__.strip()
    assert callable(main.main)


def test_propulse_children_are_exactly_the_namespace_map() -> None:
    children = {info.name for info in pkgutil.iter_modules(propulse.__path__)}

    # composition is the root's own helper module, split out of main.py (story 2.4)
    assert children == {*RINGS, "main", "composition"}


def test_adapter_children_are_exactly_the_namespace_map() -> None:
    adapters = importlib.import_module("propulse.adapters")
    children = {info.name for info in pkgutil.iter_modules(adapters.__path__)}

    assert children == {*ADAPTERS, *ADAPTER_MODULES}


def test_there_are_thirteen_uniquely_named_contracts() -> None:
    names = [contract["name"] for contract in _contracts()]

    assert len(names) == CONTRACT_COUNT
    assert len(set(names)) == CONTRACT_COUNT


def test_the_store_owns_the_database_drivers() -> None:
    contract = _contract(STORE_CONTRACT)
    exempt = {"propulse.adapters.store", "propulse.adapters.store.**"}
    ignored = {tuple(rule.split(" -> ")) for rule in contract["ignore_imports"]}

    assert contract["type"] == "forbidden"
    assert set(contract["source_modules"]) == PROJECT_ROOTS
    assert set(contract["forbidden_modules"]) == DB_DRIVERS
    assert {importer for importer, _ in ignored} == exempt
    assert ignored == {(importer, driver) for importer in exempt for driver in DB_DRIVERS}


def test_model_clients_live_in_the_llm_adapter() -> None:
    contract = _contract(MODEL_CLIENTS_CONTRACT)
    exempt = {"propulse.adapters.llm", "propulse.adapters.llm.**"}
    ignored = {tuple(rule.split(" -> ")) for rule in contract["ignore_imports"]}

    assert contract["type"] == "forbidden"
    assert set(contract["source_modules"]) == PROJECT_ROOTS
    assert set(contract["forbidden_modules"]) == MODEL_CLIENTS
    assert ignored == {(importer, client) for importer in exempt for client in MODEL_CLIENTS}


def test_tracing_lives_in_the_tracing_adapter_only() -> None:
    # Story 4.1: the Ensemble is traced through langchain-core's run tree, with no direct import.
    contract = _contract(TRACING_CONTRACT)
    exempt = {"propulse.adapters.tracing", "propulse.adapters.tracing.**"}
    ignored = {tuple(rule.split(" -> ")) for rule in contract["ignore_imports"]}

    assert contract["type"] == "forbidden"
    assert set(contract["source_modules"]) == PROJECT_ROOTS
    assert set(contract["forbidden_modules"]) == TRACING_SDKS
    assert ignored == {(importer, sdk) for importer in exempt for sdk in TRACING_SDKS}


def test_every_ring_but_ensemble_is_a_langgraph_containment_source() -> None:
    sources = set(_contract("LangGraph is contained in the Ensemble")["source_modules"])
    rings = {f"propulse.{ring}" for ring in RINGS if ring != "ensemble"}

    assert rings <= sources


def test_only_the_composition_root_may_reach_the_ensemble() -> None:
    contract = _contract("LangGraph is contained in the Ensemble")
    roots = {"propulse.main", "propulse.composition"}
    ignored = {tuple(rule.split(" -> ")) for rule in contract["ignore_imports"]}

    assert roots <= set(contract["source_modules"])
    assert ignored == {
        (root, target) for root in roots for target in ("propulse.ensemble", "propulse.ensemble.**")
    }


@pytest.mark.parametrize("name", RING_CONTRACTS)
def test_ring_contract_forbids_exactly_the_io_list(name: str) -> None:
    contract = _contract(name)
    external = {
        module
        for module in contract["forbidden_modules"]
        if module.split(".")[0] not in PROJECT_ROOTS
    }

    assert contract["type"] == "forbidden"
    assert external == IO


def test_html_parsing_lives_in_the_careers_adapter() -> None:
    contract = _contract("HTML parsing lives in the careers adapter")

    assert contract["type"] == "forbidden"
    assert set(contract["source_modules"]) == PROJECT_ROOTS
    assert contract["forbidden_modules"] == ["html"]
    assert set(contract["ignore_imports"]) == {
        "propulse.adapters.careers.html_text -> html",
        "propulse.api.gate_page -> html",
        "propulse.api.package_page -> html",
    }
