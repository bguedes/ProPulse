"""The result every stage returns (AD-10, AD-19): ``ok``, ``degraded`` or ``failed``.

``ok``: the artifact is complete and trustworthy. ``degraded``: the stage fell back or was
held back (the cost cap), and the UI names why. ``failed``: no usable artifact. A stage never
raises across this boundary for a failure of its own work.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type StageStatus = Literal["ok", "degraded", "failed"]


class StageResult[T: BaseModel](BaseModel):
    """What one stage run produced.

    Attributes:
        status: ``ok``, ``degraded`` or ``failed``.
        reason: Why it is not ``ok``, displayable; ``None`` when ``ok``. It names a role,
            a provider or a remedy, never Offer or CV text.
        run_key: The run's key, when the stage got as far as deriving it.
        duration_ms: How long the run took.
        artifact: The artifact, when ``ok``.
        cache_hit: The artifact was a stored result, returned without a model call.
        kept_current: A rerun's flagged result was left unstored, so the adaptation already
            current under its key stays current (the adaptation stage's ``KeptClean``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: StageStatus
    reason: str | None = None
    run_key: str | None = None
    duration_ms: int = Field(default=0, ge=0)
    artifact: T | None = None
    cache_hit: bool = False
    kept_current: bool = False
