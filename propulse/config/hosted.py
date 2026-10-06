"""What leaves the machine, and which hosted keys are missing (story 2.12, ADR-0009).

Two readings of the validated routing, both given a :data:`HasKey` that says whether a hosted
row's key is present. Neither reads a key's value beyond that, and neither calls a model.

- :func:`missing_keys`: one refusal line per :class:`LlmRole` whose own row is hosted and whose
  key is absent or blank. Boot and the ``gate`` command refuse on them (exit 5). A fallback-only
  row without a key is never a refusal: the gateway skips it, as in story 2.11.
- :func:`hosted_routes`: every role whose own row is hosted, plus every hosted fallback row in a
  role's chain whose key is present (a fallback without a key cannot be reached, so it cannot
  leave). The gate page, the ``gate`` report and every start list them.
- :func:`langfuse_keys` (story 4.8, ADR-0011): the two Langfuse keys tracing needs, or ``None``.
- :func:`first_hosted_role` (story 9.4): the first role a generation job calls that may leave the
  machine, which pauses overnight generation unless Bruno opted in.
"""

from collections.abc import Callable, Mapping
from typing import Final

from propulse.config.models import ModelConfig, ModelRow
from propulse.config.settings import Settings
from propulse.domain.llm import HostedRoute, LlmRole, Provider

ANTHROPIC_KEY_NAME: Final = "anthropic"
KEY_SET_COMMAND: Final = "uv run python -m companion key set {name}"
MISSING_KEY: Final = "{role} is routed to {name} but its key is missing: run " + KEY_SET_COMMAND

type HasKey = Callable[[ModelRow], bool]


def key_name(row: ModelRow) -> str:
    """The name ``companion key set`` takes for ``row``'s key: ``anthropic`` or the endpoint."""
    if row.provider is Provider.OPENAI_COMPATIBLE and row.endpoint is not None:
        return row.endpoint
    return ANTHROPIC_KEY_NAME


def key_presence(
    config: ModelConfig, *, anthropic_key: str | None, environ: Mapping[str, str]
) -> HasKey:
    """Build the check of whether a hosted row's key is present; a local row always passes.

    Args:
        config: The validated routing, for the endpoints' key variables.
        anthropic_key: The Anthropic key the settings read, or ``None``.
        environ: Where the endpoint keys are read, ``PROPULSE_LLM_KEY_<ENDPOINT>``.

    Returns:
        A callable that is ``True`` when the row is local or its key is present and not blank.
    """

    def has_key(row: ModelRow) -> bool:
        if row.provider.is_local:
            return True
        if row.provider is Provider.ANTHROPIC:
            return bool((anthropic_key or "").strip())
        endpoint = config.endpoints.get(row.endpoint or "")
        return endpoint is not None and bool(environ.get(endpoint.key_variable, "").strip())

    return has_key


def missing_keys(config: ModelConfig, has_key: HasKey) -> tuple[str, ...]:
    """One refusal line per role whose own row is hosted and has no key, in role order.

    Each line names the role, the endpoint (``anthropic`` for Anthropic) and the command that
    stores the key; never a value.
    """
    return tuple(
        MISSING_KEY.format(role=role.value, name=key_name(row))
        for role in LlmRole
        if not (row := config.for_role(role)).provider.is_local and not has_key(row)
    )


def _data_policy(config: ModelConfig, row: ModelRow) -> str:
    if row.provider is Provider.ANTHROPIC:
        return config.anthropic_data_policy
    return config.endpoints[row.endpoint or ""].data_policy


def hosted_routes(config: ModelConfig, has_key: HasKey) -> tuple[HostedRoute, ...]:
    """Every route a role's input may take off the machine, in role then chain order.

    Args:
        config: The validated routing.
        has_key: Whether a hosted row's key is present.

    Returns:
        A role's own hosted row, whatever its key; a hosted fallback row only when its key is
        present, marked ``fallback``. Empty when everything runs locally.
    """
    routes: list[HostedRoute] = []
    for role in LlmRole:
        for depth, row in enumerate(config.chain(role)):
            fallback = depth > 0
            if row.provider.is_local or (fallback and not has_key(row)):
                continue
            routes.append(
                HostedRoute(
                    role=role,
                    provider=row.provider,
                    endpoint=row.endpoint,
                    model=row.model,
                    data_policy=_data_policy(config, row),
                    fallback=fallback,
                )
            )
    return tuple(routes)


GENERATION_ROLES: Final = (LlmRole.CV_ADAPTER, LlmRole.CLAIM_EXTRACTOR, LlmRole.ANSWER_DRAFTER)
"""The roles every generation job calls."""
ENSEMBLE_ROLES: Final = (
    LlmRole.ENSEMBLE_ATS,
    LlmRole.ENSEMBLE_RECRUITER,
    LlmRole.ENSEMBLE_BALANCED,
    LlmRole.JUDGE,
)
"""The roles it calls too while ``PROPULSE_ENSEMBLE`` is on."""


def first_hosted_role(config: ModelConfig, has_key: HasKey, *, ensemble: bool) -> LlmRole | None:
    """The first role a generation job calls that has a hosted route; ``None`` when all are local.

    Args:
        config: The validated routing.
        has_key: Whether a hosted row's key is present (a fallback without one is unreachable).
        ensemble: Whether generation runs the Ensemble, whose roles then count too.
    """
    roles = GENERATION_ROLES + (ENSEMBLE_ROLES if ensemble else ())
    hosted = {route.role for route in hosted_routes(config, has_key)}
    return next((role for role in roles if role in hosted), None)


def langfuse_keys(settings: Settings) -> tuple[str, str] | None:
    """The Langfuse public and secret keys, stripped; ``None`` when either is absent or blank."""
    public = settings.langfuse_public_key
    secret = settings.langfuse_secret_key
    pair = (
        "" if public is None else public.get_secret_value().strip(),
        "" if secret is None else secret.get_secret_value().strip(),
    )
    return pair if all(pair) else None
