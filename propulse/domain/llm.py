"""The vocabulary of model calls: the closed set of roles, the providers and a chat message.

A caller names a :class:`LlmRole`, never a provider or a model. ``config/models.toml`` maps
each role to one :class:`Provider` and one model, and only the LLM gateway reads that map.
"""

from enum import StrEnum, unique
from typing import Literal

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
    """Where a model runs: Ollama or LM Studio on the host (local), or the Anthropic cloud."""

    OLLAMA = "ollama"
    LMSTUDIO = "lmstudio"
    ANTHROPIC = "anthropic"

    @property
    def is_local(self) -> bool:
        """Whether the model runs on the host: cost 0, never counted or blocked."""
        return self is not Provider.ANTHROPIC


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
