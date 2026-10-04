"""The Ensemble joins generation (story 4.3b): a winner adopted, or the baseline kept and why.

When the Judge picks a winner, the winner is stored as the Offer's adapted CV under the baseline
adaptation's cache key, with a run key of its own derived from the stored Ensemble run
(:func:`adopted_run_key`), so every reader of the current adaptation reads it. Otherwise the
baseline stays, and an :class:`NewEnsembleFallback` records why, against the baseline
adaptation it kept, so the Application Brief can say so. A reason names statuses, adapters,
gates and error types only, never a word of a CV.
"""

from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from propulse.domain.ensemble import RunStatus
from propulse.domain.ensemble_record import NewEnsembleRecord
from propulse.domain.hashing import short_hash
from propulse.domain.run_keys import KEY_SEPARATOR

ADOPT_STAGE: Final = "ensemble:adopt"
"""The stage an adopted winner's run key is derived from."""
MAX_FALLBACK_REASON_LENGTH: Final = 700
"""The longest stored fallback reason, in characters: a run reason (600) and its preamble."""
_KEY_PATTERN: Final = r"^[0-9a-f]{16}$"


def adopted_run_key(run_key: str, run_id: UUID) -> str:
    """``short_hash(ensemble:adopt | run_key | run_id)``: one adoption per stored run.

    Args:
        run_key: The whole Ensemble run's key (stage ``ensemble``).
        run_id: The stored run's id, so a re-run on the same inputs is adopted under a new key.
    """
    return short_hash(KEY_SEPARATOR.join((ADOPT_STAGE, run_key, str(run_id))))


def fallback_reason(record: NewEnsembleRecord) -> str | None:
    """Why ``record`` gives no CV to adopt, or ``None`` when it has a winner.

    ``no candidate survived: <the run's reason>`` with no survivor; ``the Judge was
    unavailable: <its failure>`` when the Judge gave no decision.
    """
    if record.winner is not None:
        return None
    if record.status is RunStatus.JUDGE_UNAVAILABLE:
        return clip_reason(f"the Judge was unavailable: {record.judge_failure}")
    return clip_reason(f"no candidate survived: {record.reason}")


def clip_reason(reason: str) -> str:
    """``reason`` on one line, cut to :data:`MAX_FALLBACK_REASON_LENGTH` characters."""
    flat = " ".join(reason.split())
    return flat[:MAX_FALLBACK_REASON_LENGTH] or "no reason given"


class NewEnsembleFallback(BaseModel):
    """The baseline kept because the Ensemble gave no CV, before the store dates it.

    Attributes:
        offer_id: The Offer.
        adaptation_run_key: The run key of the baseline adaptation kept.
        ensemble_run_id: The stored Ensemble run that gave no winner; ``None`` when the
            Ensemble raised before storing one.
        reason: Why, on one line: statuses, adapters, gates and error types only.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    offer_id: UUID
    adaptation_run_key: str = Field(pattern=_KEY_PATTERN)
    ensemble_run_id: UUID | None = None
    reason: str = Field(min_length=1, max_length=MAX_FALLBACK_REASON_LENGTH)

    @field_validator("reason")
    @classmethod
    def _one_line(cls, value: str) -> str:
        if len(value.splitlines()) > 1:
            raise ValueError("must be one line")
        return value


class EnsembleFallback(NewEnsembleFallback):
    """A stored fallback.

    Attributes:
        id: Its id (UUIDv7).
        created_at: When it was stored, UTC, ISO 8601.
    """

    id: UUID
    created_at: str
