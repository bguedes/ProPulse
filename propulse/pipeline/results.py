"""The result every stage returns (AD-10, AD-19): ``ok``, ``degraded`` or ``failed``.

``ok``: the artifact is complete and trustworthy. ``degraded``: the stage fell back or was
held back (the cost cap), and the UI names why. ``failed``: no usable artifact. A stage never
raises across this boundary for a failure of its own work.

The Scorer alone may also answer ``skipped`` (quick fix QF-2): an Offer with too little text to
score, for which no model was called. It returns a :class:`ScoreResult`, whose status is a
:data:`ScoreStatus`; :data:`StageStatus`, and so every job, job event and generation result,
never holds ``skipped``.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

type StageStatus = Literal["ok", "degraded", "failed"]
type ScoreStatus = Literal["ok", "degraded", "failed", "skipped"]
"""The Scorer's statuses: :data:`StageStatus` plus ``skipped`` (no model call, QF-2)."""


class _ResultFields[T: BaseModel](BaseModel):
    """The fields every stage result shares; the status is each subclass's own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str | None = None
    run_key: str | None = None
    duration_ms: int = Field(default=0, ge=0)
    artifact: T | None = None
    cache_hit: bool = False
    kept_current: bool = False
    cost_capped: bool = False
    rejected: bool = False


class StageResult[T: BaseModel](_ResultFields[T]):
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
        cost_capped: The cost cap refused one of the run's calls (story 9.4), whatever the
            status: a structured mark, never read from the reason.
        rejected: Every attempt failed a blocking gate; the rejection is stored (9.4).
    """

    status: StageStatus


class ScoreResult[T: BaseModel](_ResultFields[T]):
    """What one Scorer run produced: a :class:`StageResult` that may also be ``skipped``.

    Attributes:
        status: ``ok``, ``degraded``, ``failed``, or ``skipped`` when the Offer has too little
            text to score (``reason`` is then ``insufficient_text``) and no model was called.
    """

    status: ScoreStatus
