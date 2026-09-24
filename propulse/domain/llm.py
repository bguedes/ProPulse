"""The vocabulary of model calls: the closed set of roles, the providers and a chat message.

A caller names a :class:`LlmRole`, never a provider or a model. ``config/models.toml`` maps
each role to one :class:`Provider` and one model, and only the LLM gateway reads that map.
"""

from enum import StrEnum, unique
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict


@unique
class LlmRole(StrEnum):
    """Every job a model is asked to do; each one has exactly one row in ``models.toml``."""

    SCORER = "SCORER"
    CV_ADAPTER = "CV_ADAPTER"
    CLAIM_EXTRACTOR = "CLAIM_EXTRACTOR"
    ENSEMBLE_ATS = "ENSEMBLE_ATS"
    ENSEMBLE_RECRUITER = "ENSEMBLE_RECRUITER"
    ENSEMBLE_BALANCED = "ENSEMBLE_BALANCED"
    JUDGE = "JUDGE"
    ANSWER_DRAFTER = "ANSWER_DRAFTER"
    CV_IMPORTER = "CV_IMPORTER"


@unique
class Provider(StrEnum):
    """Where a model runs: Ollama or LM Studio on the host (local), or hosted.

    Hosted models run on Anthropic, or on an OpenAI-compatible endpoint Bruno declares in
    ``config/providers.toml`` (ADR-0009).
    """

    OLLAMA = "ollama"
    LMSTUDIO = "lmstudio"
    ANTHROPIC = "anthropic"
    OPENAI_COMPATIBLE = "openai_compatible"

    @property
    def is_local(self) -> bool:
        """Whether the model runs on the host: cost 0, never counted or blocked."""
        return self in LOCAL_PROVIDERS


LOCAL_PROVIDERS: Final[frozenset[Provider]] = frozenset({Provider.OLLAMA, Provider.LMSTUDIO})
"""The providers that run on the host; every other provider is hosted, metered and capped."""


type MessageRole = Literal["system", "user", "assistant"]


class ChatMessage(BaseModel):
    """One turn of a conversation sent to a model.

    Attributes:
        role: ``system``, ``user`` or ``assistant``.
        content: The text of the turn. It never reaches a log line or an audit row.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: MessageRole
    content: str


CACHE_PROVIDER_LABEL: Final = "cache"


def provider_label(provider: str | None, endpoint: str | None) -> str:
    """Name where a call went: the provider, the endpoint on ``openai_compatible``, or ``cache``.

    The one helper for the cost report's lines and the roles that leave the machine.

    Args:
        provider: A :class:`Provider` value; ``None`` for a stage-cache hit.
        endpoint: The endpoint of an ``openai_compatible`` call; ``None`` otherwise, or on a
            ledger entry written before endpoints were recorded.

    Returns:
        ``anthropic``, ``ollama``, ``lmstudio``, ``cache``, or the endpoint's name
        (``openai_compatible`` for an older entry that has none).
    """
    if provider is None:
        return CACHE_PROVIDER_LABEL
    if provider == Provider.OPENAI_COMPATIBLE.value and endpoint:
        return endpoint
    return provider


class HostedRoute(BaseModel):
    """One way a role's input leaves the machine: its own hosted row, or a reachable fallback.

    Attributes:
        role: The :class:`LlmRole` whose input is sent.
        provider: ``anthropic`` or ``openai_compatible``.
        endpoint: The ``providers.toml`` endpoint of an ``openai_compatible`` row; ``None``
            on Anthropic.
        model: The provider's model name.
        data_policy: The one-line note on what the provider does with the data it receives.
        fallback: ``True`` when the row is reached only as a fallback of the role's own row.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: LlmRole
    provider: Provider
    endpoint: str | None = None
    model: str
    data_policy: str
    fallback: bool = False

    @property
    def provider_label(self) -> str:
        """The endpoint's name on an ``openai_compatible`` row, the provider's otherwise."""
        return provider_label(self.provider.value, self.endpoint)
