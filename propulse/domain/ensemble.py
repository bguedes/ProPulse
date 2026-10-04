"""The Ensemble's vocabulary: its adapters, its candidates and one run's outcome (AD-12, AD-19).

Three adapters write a candidate CV each, concurrently (story 4.1): ``ats`` optimises for the
applicant tracking system, ``recruiter`` for the human reader, and ``balanced`` for both at
once. Each adapter answers through its own :class:`~propulse.domain.llm.LlmRole`, so its model
is configuration (AD-3). A node that times out or raises is dropped, and the others' candidates
are kept: an :class:`EnsembleRun` holds both. The node itself is never run again; its gateway
call retries as its ``models.toml`` row allows, within the role's call budget.

These models are the only definition of a candidate (AD-19): the Ensemble produces them, and
the store, the gates and the Judge of stories 4.2 to 4.4 will consume them.
"""

from enum import StrEnum, unique
from typing import Final, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from propulse.domain.cv import CvDocument
from propulse.domain.llm import LlmRole
from propulse.domain.run_keys import stage_run_key

STAGE_PREFIX: Final = "ensemble:"
TIMEOUT_REASON: Final = "timeout"
"""The reason a node is dropped when it exceeded its timeout; any other names an error type."""
NODE_TIMEOUT_MARGIN_S: Final = 30.0
"""What a node's timeout adds to its role's call budget, in seconds. The gateway's own deadline
ends the call first; the node timeout is only a safety net."""
MAX_REASON_LENGTH: Final = 100


@unique
class EnsembleAdapter(StrEnum):
    """The three adapters, in the fixed order they are shown and run."""

    ATS = "ats"
    RECRUITER = "recruiter"
    BALANCED = "balanced"

    @property
    def role(self) -> LlmRole:
        """The role whose ``models.toml`` row answers this adapter."""
        return ADAPTER_ROLES[self]

    @property
    def stage(self) -> str:
        """The stage name its run key is derived from: ``ensemble:<adapter>``."""
        return f"{STAGE_PREFIX}{self.value}"


ADAPTER_ROLES: Final[dict[EnsembleAdapter, LlmRole]] = {
    EnsembleAdapter.ATS: LlmRole.ENSEMBLE_ATS,
    EnsembleAdapter.RECRUITER: LlmRole.ENSEMBLE_RECRUITER,
    EnsembleAdapter.BALANCED: LlmRole.ENSEMBLE_BALANCED,
}


def ensemble_run_key(
    adapter: EnsembleAdapter, offer_id: UUID, input_hash: str, config_version: str
) -> str:
    """``short_hash(ensemble:<adapter> | offer_id | input_hash | config_version)`` (AD-8)."""
    return stage_run_key(adapter.stage, offer_id, input_hash, config_version)


def section_headings(cv: CvDocument) -> tuple[str, ...]:
    """The CV's non-empty sections, each with its item count: never a word of its text.

    Returns:
        For example ``("header", "summary (3)", "experience (5)", "languages (2)")``, in the
        document's order.
    """
    headings: list[str] = []
    for name in CvDocument.model_fields:
        value = getattr(cv, name)
        if isinstance(value, tuple):
            if value:
                headings.append(f"{name} ({len(value)})")
        else:
            headings.append(name)
    return tuple(headings)


class CvCandidate(BaseModel):
    """One adapter's candidate CV, not yet gated or judged.

    Attributes:
        adapter: The adapter that wrote it.
        role: That adapter's role.
        cv: The candidate CV, its header put back verbatim.
        duration_ms: How long its node ran, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    role: LlmRole
    cv: CvDocument
    duration_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def _role_matches(self) -> Self:
        if self.role is not self.adapter.role:
            raise ValueError(f"the {self.adapter.value} adapter answers as {self.adapter.role}")
        return self


class DroppedNode(BaseModel):
    """An adapter whose node produced no candidate.

    Attributes:
        adapter: The adapter.
        reason: ``timeout``, or the type of the error its node raised; never a message. A
            longer reason is cut to :data:`MAX_REASON_LENGTH` characters, never refused, since
            it is built inside LangGraph's error handler.
        duration_ms: How long its node ran before it was dropped, in milliseconds.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: EnsembleAdapter
    reason: str = Field(min_length=1, max_length=MAX_REASON_LENGTH)
    duration_ms: int = Field(default=0, ge=0)

    @field_validator("reason", mode="before")
    @classmethod
    def _cut(cls, value: object) -> object:
        return value[:MAX_REASON_LENGTH] if isinstance(value, str) else value

    @property
    def role(self) -> LlmRole:
        """The adapter's role."""
        return self.adapter.role


class EnsembleRun(BaseModel):
    """One Ensemble run: the candidates written and the nodes dropped, each adapter once.

    Attributes:
        candidates: The candidates, in adapter order.
        dropped: The dropped nodes, in adapter order.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    candidates: tuple[CvCandidate, ...] = ()
    dropped: tuple[DroppedNode, ...] = ()

    @model_validator(mode="after")
    def _each_adapter_once(self) -> Self:
        adapters = [item.adapter for item in self.candidates]
        adapters += [item.adapter for item in self.dropped]
        if len(adapters) != len(set(adapters)):
            raise ValueError("an adapter appears more than once in an Ensemble run")
        return self
