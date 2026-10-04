"""The model routing file, ``models.toml``: strict loading and validation at boot (AD-2, AD-3).

Every :class:`LlmRole` must have a ``[roles.<ROLE>]`` row. A row that is not a role is allowed
only as some row's ``fallback`` (``JUDGE_CLOUD``), so no caller can name it. Loading fails on
the first problem with a :class:`ModelConfigError` whose one-line message names the role or key
and the fix. Nothing here calls a model.

An ``openai_compatible`` row names an endpoint declared in ``providers.toml`` (ADR-0009). A
row's ``effort`` must be one its reasoning style can express: ``reasoning_effort`` on LM Studio
rows, the endpoint's own style on ``openai_compatible`` rows, ``low``/``medium``/``high`` on
anthropic rows; Ollama rows set none.
"""

import json
import math
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from propulse.config.providers import (
    DEFAULT_ANTHROPIC_DATA_POLICY,
    STYLE_EFFORTS,
    Endpoint,
    EndpointConfig,
    load_endpoints,
)
from propulse.config.providers import (
    ModelConfigError as ModelConfigError,  # re-exported: every caller imports it from here
)
from propulse.domain.ensemble import ADAPTER_ROLES
from propulse.domain.hashing import short_hash
from propulse.domain.llm import LlmRole, Provider

DEFAULT_MODELS_PATH: Final = Path(__file__).with_name("models.toml")
ROLES_TABLE: Final = "roles"
SAMPLING_KEYS: Final = ("temperature", "seed")
MAX_RETRIES_LIMIT: Final = 10
DEFAULT_MAX_OUTPUT_TOKENS: Final = 16000

type Effort = Literal["none", "low", "medium", "high"]

ANTHROPIC_EFFORTS: Final = frozenset({"low", "medium", "high"})
LMSTUDIO_REASONING_STYLE: Final = "reasoning_effort"


class ImportBudgetError(ValueError):
    """The CV import budget, or the read timeout derived from it, is not usable."""


class ModelRow(BaseModel):
    """One ``[roles.<name>]`` row.

    Attributes:
        name: The row's name: an :class:`LlmRole` value, or a fallback-only name.
        provider: Where the model runs.
        model: The provider's model name.
        effort: ``none``, ``low``, ``medium`` or ``high``: required on anthropic rows (not
            ``none``); optional on lmstudio and openai_compatible rows, within what their
            reasoning style can express; not allowed on ollama rows.
        endpoint: The ``providers.toml`` endpoint of an ``openai_compatible`` row; only there.
        timeout_s: The most one attempt may take, in seconds.
        max_retries: Extra attempts after a schema violation or a transient failure.
        fallback: The row tried once after this one is exhausted, if any.
        temperature: The pinned sampling temperature: required on local rows, optional on
            openai_compatible rows, not allowed on anthropic rows.
        seed: The pinned sampling seed, under the same rule as ``temperature``.
        max_output_tokens: The most a reply may hold, sent as ``max_tokens`` (or the
            endpoint's field) and priced whole by the cost projection; hosted rows only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    provider: Provider
    model: Annotated[str, Field(min_length=1)]
    effort: Effort | None = None
    endpoint: Annotated[str, Field(min_length=1)] | None = None
    timeout_s: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    max_retries: Annotated[StrictInt, Field(ge=0, le=MAX_RETRIES_LIMIT)]
    fallback: Annotated[str, Field(min_length=1)] | None = None
    temperature: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None
    seed: StrictInt | None = None
    max_output_tokens: Annotated[StrictInt, Field(ge=1)] = DEFAULT_MAX_OUTPUT_TOKENS

    @property
    def price_key(self) -> str:
        """The row's ``pricing.toml`` model key: ``<endpoint>:<model>`` on an endpoint."""
        if self.provider is Provider.OPENAI_COMPATIBLE:
            return f"{self.endpoint}:{self.model}"
        return self.model


@dataclass(frozen=True)
class ModelConfig:
    """The validated routing: every role has a row, and every fallback chain ends.

    Attributes:
        rows: Every row, by name, read-only.
        endpoints: The declared ``providers.toml`` endpoints, by name, read-only.
        anthropic_data_policy: The note shown beside a role routed to Anthropic.
    """

    rows: Mapping[str, ModelRow]
    endpoints: Mapping[str, Endpoint] = field(default_factory=lambda: MappingProxyType({}))
    anthropic_data_policy: str = DEFAULT_ANTHROPIC_DATA_POLICY

    def for_role(self, role: LlmRole) -> ModelRow:
        """The row configured for ``role``; validation guarantees it exists."""
        return self.rows[role.value]

    def hosted_rows(self) -> tuple[ModelRow, ...]:
        """Every row whose model does not run on the host, in file order."""
        return tuple(row for row in self.rows.values() if not row.provider.is_local)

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


@dataclass(frozen=True)
class CallBudgets:
    """The call budgets the serving app wires, each from :func:`call_budget`, in seconds.

    Attributes:
        cv_import: One ``CV_IMPORTER`` call.
        score: One ``SCORER`` call.
        adapt: One ``CV_ADAPTER`` call.
        extract: One ``CLAIM_EXTRACTOR`` call.
        answer: One ``ANSWER_DRAFTER`` call.
        ensemble: Each Ensemble adapter role's call (story 4.1), and the ``JUDGE`` call
            (story 4.3).
    """

    cv_import: float
    score: float
    adapt: float
    extract: float
    answer: float
    ensemble: Mapping[LlmRole, float]

    @classmethod
    def of(cls, config: "ModelConfig") -> "CallBudgets":
        """Every budget of ``config``.

        Raises:
            ImportBudgetError: A budget is not a positive finite number; it names the row.
        """
        return cls(
            cv_import=cv_import_budget(config),
            score=call_budget(config, LlmRole.SCORER),
            adapt=call_budget(config, LlmRole.CV_ADAPTER),
            extract=call_budget(config, LlmRole.CLAIM_EXTRACTOR),
            answer=call_budget(config, LlmRole.ANSWER_DRAFTER),
            ensemble=MappingProxyType(
                {
                    role: call_budget(config, role)
                    for role in (*ADAPTER_ROLES.values(), LlmRole.JUDGE)
                }
            ),
        )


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


def _row(path: Path, name: str, raw: object, endpoints: Mapping[str, Endpoint]) -> ModelRow:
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
    issue = row_problem(row, endpoints)
    if issue is not None:
        raise _fail(path, f"{where} {issue}")
    return row


def _endpoint_problem(row: ModelRow, endpoints: Mapping[str, Endpoint]) -> str | None:
    if row.provider is not Provider.OPENAI_COMPATIBLE:
        if row.endpoint is not None:
            return (
                "key 'endpoint' is only allowed on an openai_compatible row, not on an "
                f"{row.provider.value} row: remove it"
            )
        return None
    if row.endpoint is None:
        return "key 'endpoint' is required on an openai_compatible row: name a providers.toml entry"
    if row.endpoint not in endpoints:
        return (
            f"key 'endpoint' names {row.endpoint!r}, which providers.toml does not declare: "
            "declare it or fix the name"
        )
    return None


def _effort_problem(row: ModelRow, endpoints: Mapping[str, Endpoint]) -> str | None:
    provider = row.provider
    if provider is Provider.ANTHROPIC:
        if row.effort is None:
            return "key 'effort' is required on an anthropic row: set it"
        if row.effort not in ANTHROPIC_EFFORTS:
            return (
                f"key 'effort' {row.effort!r} is not valid on an anthropic row: use low, "
                "medium or high"
            )
        return None
    if row.effort is None:
        return None
    if provider is Provider.OLLAMA:
        return "key 'effort' is not allowed on an ollama row: remove it"
    style = (
        LMSTUDIO_REASONING_STYLE
        if provider is Provider.LMSTUDIO
        else endpoints[row.endpoint or ""].reasoning_style
    )
    accepted = STYLE_EFFORTS[style]
    if row.effort not in accepted:
        allowed = ", ".join(sorted(accepted)) or "no effort"
        return (
            f"key 'effort' {row.effort!r} cannot be expressed in the {style!r} reasoning style "
            f"(it accepts {allowed}): change or remove it"
        )
    return None


def _sampling_problem(row: ModelRow) -> str | None:
    for key in SAMPLING_KEYS:
        value = getattr(row, key)
        if row.provider is Provider.ANTHROPIC and value is not None:
            return (
                f"key {key!r} is not allowed on an anthropic row (Claude rejects sampling "
                "parameters): remove it"
            )
        if row.provider.is_local and value is None:
            return f"key {key!r} is required on an {row.provider.value} row: pin it"
    return None


def row_problem(row: ModelRow, endpoints: Mapping[str, Endpoint]) -> str | None:
    """Why ``row`` cannot be used with the declared ``endpoints``; ``None`` when it can.

    Checks the endpoint first, then the effort against the row's reasoning style, then the
    pinned sampling. The bench validates the rows it builds with it too.
    """
    return (
        _endpoint_problem(row, endpoints)
        or _effort_problem(row, endpoints)
        or _sampling_problem(row)
    )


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


def load_model_config(
    path: Path = DEFAULT_MODELS_PATH, endpoints: EndpointConfig | None = None
) -> ModelConfig:
    """Read and validate ``models.toml``.

    Args:
        path: The routing file; the one shipped next to this module by default.
        endpoints: The validated ``providers.toml``; the shipped one by default.

    Returns:
        The validated routing, carrying the declared endpoints.

    Raises:
        ModelConfigError: The file is unreadable or invalid; the message names the role or key.
            ``providers.toml`` failing to load raises its own subclass, naming the entry.
    """
    loaded = load_endpoints() if endpoints is None else endpoints
    declared = loaded.endpoints
    document = _read(path)
    unknown = sorted(set(document) - {ROLES_TABLE})
    if unknown:
        raise _fail(path, f"unknown top-level key {unknown[0]!r}: remove it")
    table = document.get(ROLES_TABLE)
    if not isinstance(table, dict):
        raise _fail(path, "has no [roles] table: add one row per LlmRole")
    rows = {name: _row(path, name, raw, declared) for name, raw in table.items()}
    _check_fallbacks(path, rows)
    _check_coverage(path, rows)
    return ModelConfig(
        rows=MappingProxyType(rows),
        endpoints=declared,
        anthropic_data_policy=loaded.anthropic_data_policy,
    )
