"""The hosted endpoints file, ``providers.toml``: strict loading and validation at boot (ADR-0009).

Each ``[endpoints.<name>]`` table declares one OpenAI-compatible endpoint a ``models.toml`` row
may route to with ``provider = "openai_compatible"`` and ``endpoint = "<name>"``. Its
``base_url`` must be ``https://``, with no query, fragment or credentials; its path is kept
(``/v1``), and requests go to ``{base_url}/chat/completions``. Loading fails on the first
problem with a :class:`ProvidersConfigError`, a :class:`ModelConfigError` so boot exits 5 on it
too, whose one-line message names the entry and the fix. The shipped file declares none.

The optional ``[anthropic]`` table holds one key, ``data_policy``: the note shown beside a role
routed to Anthropic. Without it, :data:`DEFAULT_ANTHROPIC_DATA_POLICY` is shown.

A declared endpoint's key is read from :func:`key_variable` in the process environment, never
from a file. Nothing here reads a key or calls an endpoint.
"""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_PROVIDERS_PATH: Final = Path(__file__).with_name("providers.toml")
ENDPOINTS_TABLE: Final = "endpoints"
ANTHROPIC_TABLE: Final = "anthropic"
DATA_POLICY_KEY: Final = "data_policy"
DEFAULT_ANTHROPIC_DATA_POLICY: Final = (
    "Anthropic API, under Anthropic's commercial terms (anthropic.com/legal/commercial-terms): "
    "check them for retention and training"
)
KEY_VARIABLE_PREFIX: Final = "PROPULSE_LLM_KEY_"
NAME_PATTERN: Final = r"^[a-z][a-z0-9-]{0,31}$"
HTTPS: Final = "https"
RESERVED_NAMES: Final = frozenset(
    {"anthropic", "cache", "imap", "langfuse", "ollama", "lmstudio", "openai_compatible"}
)
"""Names an endpoint cannot take: Anthropic's, the mailbox's and Langfuse's keychain items
(``key set``), and the cost report's labels."""

type StructuredMode = Literal["strict_schema", "json_object"]
type ReasoningStyle = Literal["reasoning_effort", "enable_thinking", "thinking", "none"]
type MaxTokensField = Literal["max_tokens", "max_completion_tokens"]

STYLE_EFFORTS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "reasoning_effort": frozenset({"none", "low", "medium", "high"}),
        "enable_thinking": frozenset({"none", "high"}),
        "thinking": frozenset({"none", "high"}),
        "none": frozenset(),
    }
)
"""The efforts each reasoning style can express; an on/off switch only knows none and high."""


class ModelConfigError(Exception):
    """A model configuration file is not valid; the message is one remedy line.

    ``propulse.config.models`` re-exports it; every configuration error of boot is one.
    """


class ProvidersConfigError(ModelConfigError):
    """``providers.toml`` is not valid; the message names the entry and the fix."""


class Endpoint(BaseModel):
    """One declared OpenAI-compatible endpoint.

    Attributes:
        name: A lowercase slug; ``models.toml`` rows name it in ``endpoint``.
        base_url: The ``https://`` base URL, path kept, no trailing slash.
        structured_mode: ``strict_schema`` sends a strict ``json_schema`` response format;
            ``json_object`` puts the schema in the system message and asks for JSON.
        reasoning_style: How a row's ``effort`` is sent: ``reasoning_effort``,
            ``enable_thinking``, ``thinking``, or ``none`` (no effort allowed).
        max_tokens_field: The body field carrying the row's ``max_output_tokens``.
        data_policy: A one-line note on what the provider does with the data it receives.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Annotated[str, Field(pattern=NAME_PATTERN)]
    base_url: Annotated[str, Field(min_length=1)]
    structured_mode: StructuredMode
    reasoning_style: ReasoningStyle
    max_tokens_field: MaxTokensField = "max_tokens"
    data_policy: Annotated[str, Field(min_length=1, pattern=r"^[^\r\n]+$")]

    @property
    def host(self) -> str:
        """The host every request to this endpoint goes to."""
        return urlsplit(self.base_url).hostname or ""

    @property
    def chat_url(self) -> str:
        """``{base_url}/chat/completions``."""
        return f"{self.base_url}/chat/completions"

    @property
    def key_variable(self) -> str:
        """The environment variable holding this endpoint's key."""
        return key_variable(self.name)


@dataclass(frozen=True)
class EndpointConfig:
    """The validated endpoints.

    Attributes:
        endpoints: Each declared endpoint, by name, read-only.
        anthropic_data_policy: The one-line note shown beside a role routed to Anthropic.
    """

    endpoints: Mapping[str, Endpoint]
    anthropic_data_policy: str = DEFAULT_ANTHROPIC_DATA_POLICY


NO_ENDPOINTS: Final = EndpointConfig(endpoints=MappingProxyType({}))


def key_variable(name: str) -> str:
    """``PROPULSE_LLM_KEY_<NAME>``: the name upper-cased, ``-`` turned into ``_``."""
    return KEY_VARIABLE_PREFIX + name.upper().replace("-", "_")


def _fail(path: Path, message: str) -> ProvidersConfigError:
    return ProvidersConfigError(f"{path.name}: {message}")


def _read(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except OSError as err:
        raise _fail(path, f"could not be read ({type(err).__name__}): restore the file") from None
    except tomllib.TOMLDecodeError:
        raise _fail(path, "is not valid TOML: fix its syntax") from None
    except UnicodeDecodeError:
        raise _fail(path, "is not UTF-8 text: save it as UTF-8") from None


def _base_url_problem(value: str) -> str | None:
    """Why ``value`` cannot be an endpoint's base URL; ``None`` when it can."""
    try:
        parts = urlsplit(value)
        _ = parts.port  # an invalid port raises here
    except ValueError:
        return "is not a URL"
    if parts.scheme != HTTPS:
        return "must start with https://"
    if not parts.hostname:
        return "has no host"
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return "must not carry credentials: the key comes from the environment"
    if parts.query or "?" in value:
        return "must not have a query"
    if parts.fragment or "#" in value:
        return "must not have a fragment"
    if re.search(r"\s", value):
        return "must not contain whitespace"
    return None


def _endpoint(path: Path, name: str, raw: object) -> Endpoint:
    where = f"[endpoints.{name}]"
    if not isinstance(raw, dict):
        raise _fail(path, f"{where} must be a table of keys")
    unknown = sorted(set(raw) - set(Endpoint.model_fields))
    if unknown:
        raise _fail(path, f"{where} has the unknown key {unknown[0]!r}: remove it")
    try:
        endpoint = Endpoint.model_validate(raw)
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        key = ".".join(str(part) for part in first["loc"]) or "?"
        problem = "is required" if first["type"] == "missing" else "is not valid"
        raise _fail(path, f"{where} key {key!r} {problem}: {first['msg']}") from None
    if endpoint.name != name:
        raise _fail(path, f"{where} key 'name' must be {name!r}, the table's own name")
    if endpoint.name in RESERVED_NAMES:
        raise _fail(path, f"{where} name {name!r} is reserved: choose another name")
    url_problem = _base_url_problem(endpoint.base_url)
    if url_problem is not None:
        raise _fail(path, f"{where} key 'base_url' {url_problem}: fix it")
    return endpoint.model_copy(update={"base_url": endpoint.base_url.rstrip("/")})


def _anthropic_data_policy(path: Path, raw: object) -> str:
    where = f"[{ANTHROPIC_TABLE}]"
    if raw is None:
        return DEFAULT_ANTHROPIC_DATA_POLICY
    if not isinstance(raw, dict):
        raise _fail(path, f"{where} must be a table of keys")
    unknown = sorted(set(raw) - {DATA_POLICY_KEY})
    if unknown:
        raise _fail(path, f"{where} has the unknown key {unknown[0]!r}: remove it")
    note = raw.get(DATA_POLICY_KEY)
    if note is None:
        return DEFAULT_ANTHROPIC_DATA_POLICY
    if not isinstance(note, str) or not note.strip() or re.search(r"[\r\n]", note):
        raise _fail(path, f"{where} key {DATA_POLICY_KEY!r} must be one non-empty line: fix it")
    return note


def load_endpoints(path: Path = DEFAULT_PROVIDERS_PATH) -> EndpointConfig:
    """Read and validate ``providers.toml``.

    Args:
        path: The endpoints file; the one shipped next to this module by default.

    Returns:
        The validated endpoints.

    Raises:
        ProvidersConfigError: The file is unreadable or invalid; the message names the entry.
    """
    document = _read(path)
    unknown = sorted(set(document) - {ENDPOINTS_TABLE, ANTHROPIC_TABLE})
    if unknown:
        raise _fail(path, f"unknown top-level key {unknown[0]!r}: remove it")
    table = document.get(ENDPOINTS_TABLE, {})
    if not isinstance(table, dict):
        raise _fail(path, "[endpoints] must hold one table per endpoint")
    endpoints = {name: _endpoint(path, name, raw) for name, raw in table.items()}
    return EndpointConfig(
        endpoints=MappingProxyType(endpoints),
        anthropic_data_policy=_anthropic_data_policy(path, document.get(ANTHROPIC_TABLE)),
    )
