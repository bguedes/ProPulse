"""The Ensemble never builds a chat model, and no LangChain package beyond the core is installed.

ADR-0001's 2026-10-03 amendment and AD-12 allow ``langchain-core`` inside ``propulse/ensemble``
for its prompts, runnables and parsers, never its chat-model interfaces; and every other
LangChain package, each of which holds or builds a model client, stays out of the environment.
"""

import ast
import importlib.metadata
import re
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
ENSEMBLE = REPO_ROOT / "propulse" / "ensemble"
FORBIDDEN_MODULE = "langchain_core.language_models"
# ``langchain-protocol`` is ``langchain-core``'s own dependency: typed message protocols, no
# model client and no network access. It arrives with the core and is pinned by ``uv.lock``.
ALLOWED_DISTRIBUTIONS = frozenset({"langchain-core", "langchain-protocol"})


def _normalised(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def imported_modules(source: str) -> list[str]:
    """Every module a Python source imports, including ``from package import module`` names."""
    modules: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append(node.module)
            modules.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def chat_model_imports(source: str) -> list[str]:
    """The imports of ``langchain_core.language_models`` or anything under it."""
    return [
        module
        for module in imported_modules(source)
        if module == FORBIDDEN_MODULE or module.startswith(f"{FORBIDDEN_MODULE}.")
    ]


def stray_langchain(names: Iterable[str]) -> list[str]:
    """The ``langchain*`` distribution names outside the allowed set."""
    normalised = {_normalised(name) for name in names}
    return sorted(
        name
        for name in normalised
        if name.startswith("langchain") and name not in ALLOWED_DISTRIBUTIONS
    )


def test_the_ensemble_never_imports_chat_model_interfaces() -> None:
    sources = sorted(ENSEMBLE.rglob("*.py"))
    assert sources, f"no Python source found under {ENSEMBLE}"
    offending = {
        str(path.relative_to(REPO_ROOT)): found
        for path in sources
        if (found := chat_model_imports(path.read_text(encoding="utf-8")))
    }
    assert offending == {}


def test_a_chat_model_import_is_caught() -> None:
    assert chat_model_imports("from langchain_core.language_models import BaseChatModel\n")
    assert chat_model_imports("from langchain_core import language_models\n")
    assert chat_model_imports("import langchain_core.language_models.chat_models\n")
    assert chat_model_imports("from langchain_core.prompts import ChatPromptTemplate\n") == []


def test_no_langchain_distribution_beyond_the_core_is_installed() -> None:
    installed = [dist.metadata["Name"] for dist in importlib.metadata.distributions()]
    assert "langchain-core" in {_normalised(name) for name in installed}
    assert stray_langchain(installed) == []


def test_a_stray_langchain_distribution_is_caught() -> None:
    assert stray_langchain(["langchain_core", "LangChain-OpenAI", "langgraph"]) == [
        "langchain-openai"
    ]
