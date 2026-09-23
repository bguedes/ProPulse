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
ADAPTERS = ("mailbox", "llm", "store", "export", "render", "driver")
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
        "weasyprint",
    }
)
RING_CONTRACTS = (
    "Domain is pure",
    "Ports depend only on domain",
    "Pipeline and Ensemble depend only on domain, ports and observability",
    "Observability depends only on domain and ports",
)
PROJECT_ROOTS = frozenset({"propulse", "companion"})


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

    assert children == {*RINGS, "main"}


def test_adapter_children_are_exactly_the_namespace_map() -> None:
    adapters = importlib.import_module("propulse.adapters")
    children = {info.name for info in pkgutil.iter_modules(adapters.__path__)}

    assert children == set(ADAPTERS)


def test_there_are_nine_uniquely_named_contracts() -> None:
    names = [contract["name"] for contract in _contracts()]

    assert len(names) == 9
    assert len(set(names)) == 9


def test_every_ring_but_ensemble_is_a_langgraph_containment_source() -> None:
    sources = set(_contract("LangGraph is contained in the Ensemble")["source_modules"])
    rings = {f"propulse.{ring}" for ring in RINGS if ring != "ensemble"}

    assert rings <= sources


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
