"""The model routing file, ``models.toml``: strict loading and validation at boot (AD-2, AD-3).

Every :class:`LlmRole` must have a ``[roles.<ROLE>]`` row. A row that is not a role is allowed
only as some row's ``fallback`` (``JUDGE_CLOUD``), so no caller can name it. Loading fails on
the first problem with a :class:`ModelConfigError` whose one-line message names the role or key
and the fix. Nothing here calls a model.
"""

import json
import math
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole, Provider

DEFAULT_MODELS_PATH: Final = Path(__file__).with_name("models.toml")
ROLES_TABLE: Final = "roles"
SAMPLING_KEYS: Final = ("temperature", "seed")
MAX_RETRIES_LIMIT: Final = 10
DEFAULT_MAX_OUTPUT_TOKENS: Final = 16000

type Effort = Literal["low", "medium", "high"]


class ModelConfigError(Exception):
    """``models.toml`` is not valid; the message is one remedy line naming the role or key."""


class ImportBudgetError(ValueError):
    """The CV import budget, or the read timeout derived from it, is not usable."""


class ModelRow(BaseModel):
    """One ``[roles.<name>]`` row.

    Attributes:
        name: The row's name: an :class:`LlmRole` value, or a fallback-only name.
        provider: Where the model runs.
        model: The provider's model name.
        effort: ``low``, ``medium`` or ``high``; required on anthropic rows, optional and
            unused on local (ollama, lmstudio) rows.
        timeout_s: The most one attempt may take, in seconds.
        max_retries: Extra attempts after a schema violation or a transient failure.
        fallback: The row tried once after this one is exhausted, if any.
        temperature: The pinned sampling temperature; local rows only.
        seed: The pinned sampling seed; local rows only.
        max_output_tokens: The most a reply may hold, sent as ``max_tokens`` and priced whole
            by the cost projection; used on anthropic rows only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    provider: Provider
    model: Annotated[str, Field(min_length=1)]
    effort: Effort | None = None
    timeout_s: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    max_retries: Annotated[StrictInt, Field(ge=0, le=MAX_RETRIES_LIMIT)]
    fallback: Annotated[str, Field(min_length=1)] | None = None
    temperature: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    seed: StrictInt | None = None
    max_output_tokens: Annotated[StrictInt, Field(ge=1)] = DEFAULT_MAX_OUTPUT_TOKENS


@dataclass(frozen=True)
class ModelConfig:
    """The validated routing: every role has a row, and every fallback chain ends.

    Attributes:
        rows: Every row, by name, read-only.
    """

    rows: Mapping[str, ModelRow]

    def for_role(self, role: LlmRole) -> ModelRow:
        """The row configured for ``role``; validation guarantees it exists."""
        return self.rows[role.value]

    def local_providers(self) -> tuple[Provider, ...]:
        """The local providers some row routes to, in :class:`Provider` order."""
        used = {row.provider for row in self.rows.values()}
        return tuple(provider for provider in Provider if provider.is_local and provider in used)

    def chain(self, role: LlmRole) -> Iterator[ModelRow]:
        """Yield the role's row, then each fallback row in turn."""
        row: ModelRow | None = self.for_role(role)
        while row is not None:
            yield row
            row = None if row.fallback is None else self.rows[row.fallback]


def call_budget(config: ModelConfig, role: LlmRole) -> float:
    """The budget of one gateway call for ``role``: every attempt its chain allows, at full length.

    Args:
        config: The validated routing.
        role: The role.

    Returns:
        The sum of ``timeout_s × (1 + max_retries)`` over the role's row and each of its
        fallback rows, in seconds.

    Raises:
        ImportBudgetError: The sum is not a positive finite number.
    """
    rows = tuple(config.chain(role))
    budget = sum(row.timeout_s * (1 + row.max_retries) for row in rows)
    if not (math.isfinite(budget) and budget > 0):
        raise ImportBudgetError(
            f"[roles.{role.value}] timeout_s × (1 + max_retries), summed over its "
            "fallback chain, must be a positive finite number of seconds"
        )
    return budget


def cv_import_budget(config: ModelConfig) -> float:
    """The budget of one CV import gateway call: :func:`call_budget` of ``CV_IMPORTER``.

    Raises:
        ImportBudgetError: The sum is not a positive finite number.
    """
    return call_budget(config, LlmRole.CV_IMPORTER)


OUTPUT_FIELDS: Final = (
    "provider",
    "endpoint",
    "model",
    "effort",
    "temperature",
    "seed",
    "max_output_tokens",
)
"""The row fields that can change a model's answer; timeouts and retries cannot."""


def chain_version(config: ModelConfig, role: LlmRole) -> str:
    """The short hash of the output-affecting fields of the role's chain; for run keys.

    Only :data:`OUTPUT_FIELDS` count, so editing a timeout or a retry count keeps every stored
    result; a field a row does not have is left out.
    """
    rows = [
        {
            field: value
            for field, value in row.model_dump(mode="json").items()
            if field in OUTPUT_FIELDS
        }
        for row in config.chain(role)
    ]
    return short_hash(json.dumps(rows, sort_keys=True, separators=(",", ":")))


def _fail(path: Path, message: str) -> ModelConfigError:
    return ModelConfigError(f"{path.name}: {message}")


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


def _row(path: Path, name: str, raw: object) -> ModelRow:
    where = f"[roles.{name}]"
    if not isinstance(raw, dict):
        raise _fail(path, f"{where} must be a table of keys")
    unknown = sorted(set(raw) - (set(ModelRow.model_fields) - {"name"}))
    if unknown:
        raise _fail(path, f"{where} has the unknown key {unknown[0]!r}: remove it")
    try:
        row = ModelRow.model_validate({**raw, "name": name})
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        key = ".".join(str(part) for part in first["loc"]) or "?"
        problem = "is required" if first["type"] == "missing" else "is not valid"
        raise _fail(path, f"{where} key {key!r} {problem}: {first['msg']}") from None
    if row.provider is Provider.ANTHROPIC and row.effort is None:
        raise _fail(path, f"{where} key 'effort' is required on an anthropic row: set it")
    for key in SAMPLING_KEYS:
        value = getattr(row, key)
        if row.provider is Provider.ANTHROPIC and value is not None:
            raise _fail(
                path,
                f"{where} key {key!r} is not allowed on an anthropic row (Claude rejects "
                "sampling parameters): remove it",
            )
        if row.provider.is_local and value is None:
            raise _fail(
                path, f"{where} key {key!r} is required on an {row.provider.value} row: pin it"
            )
    return row


def _check_fallbacks(path: Path, rows: Mapping[str, ModelRow]) -> None:
    for row in rows.values():
        if row.fallback is not None and row.fallback not in rows:
            raise _fail(
                path,
                f"[roles.{row.name}] key 'fallback' names {row.fallback!r}, which has no "
                "row: add it or remove the fallback",
            )
    for start in rows.values():
        seen = [start.name]
        current = start
        while current.fallback is not None:
            if current.fallback in seen:
                cycle = " -> ".join([*seen[seen.index(current.fallback) :], current.fallback])
                raise _fail(path, f"fallback cycle {cycle}: break it")
            seen.append(current.fallback)
            current = rows[current.fallback]


def _check_coverage(path: Path, rows: Mapping[str, ModelRow]) -> None:
    for role in LlmRole:
        if role.value not in rows:
            raise _fail(path, f"role {role.value} has no [roles.{role.value}] row: add one")
    fallbacks = {row.fallback for row in rows.values() if row.fallback is not None}
    roles = {role.value for role in LlmRole}
    for name in rows:
        if name not in roles and name not in fallbacks:
            raise _fail(
                path,
                f"[roles.{name}] is neither an LlmRole nor any row's fallback: remove it or "
                "reference it",
            )


def load_model_config(path: Path = DEFAULT_MODELS_PATH) -> ModelConfig:
    """Read and validate ``models.toml``.

    Args:
        path: The routing file; the one shipped next to this module by default.

    Returns:
        The validated routing.

    Raises:
        ModelConfigError: The file is unreadable or invalid; the message names the role or key.
    """
    document = _read(path)
    unknown = sorted(set(document) - {ROLES_TABLE})
    if unknown:
        raise _fail(path, f"unknown top-level key {unknown[0]!r}: remove it")
    table = document.get(ROLES_TABLE)
    if not isinstance(table, dict):
        raise _fail(path, "has no [roles] table: add one row per LlmRole")
    rows = {name: _row(path, name, raw) for name, raw in table.items()}
    _check_fallbacks(path, rows)
    _check_coverage(path, rows)
    return ModelConfig(rows=MappingProxyType(rows))
