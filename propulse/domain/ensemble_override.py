"""Bruno overrules the Judge (story 4.5): his choice among a run's kept candidates.

An override is human-authored state, stored against the Application, append-only and outside
the stage artifacts (AD-23): a cache invalidation cannot erase it, and the stored Judge decision
is never changed. :class:`NewEnsembleOverride` names the run, the Judge's winner it overrules
(``None`` when the Judge gave no decision), the adapter Bruno chose and the adaptation adopting
it. A choice is live while that adaptation is the current one under the adaptation's cache key;
choosing the Judge's winner again records an override back to it.

:func:`selectable` says which adapters of a run may be chosen: its kept candidates only, never a
discarded or dropped one. :func:`override_run_key` gives the adaptation that adopts the choice a
run key of its own, so each override is adopted once.
"""

from typing import Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.ensemble import EnsembleAdapter
from propulse.domain.ensemble_record import CandidateOutcome, NewEnsembleRecord
from propulse.domain.hashing import short_hash
from propulse.domain.run_keys import KEY_SEPARATOR

OVERRIDE_STAGE: Final = "ensemble:override"
"""The stage an override's adopted run key is derived from."""
_KEY_PATTERN: Final = r"^[0-9a-f]{16}$"


def selectable(record: NewEnsembleRecord) -> tuple[EnsembleAdapter, ...]:
    """The adapters Bruno may choose in ``record``: its kept candidates, in adapter order."""
    return tuple(row.adapter for row in record.candidates if row.outcome is CandidateOutcome.KEPT)


def override_run_key(run_key: str, run_id: UUID, nonce: UUID) -> str:
    """``short_hash(ensemble:override | run_key | run_id | nonce)``: one adoption per override.

    Args:
        run_key: The whole Ensemble run's key (stage ``ensemble``).
        run_id: The stored run's id.
        nonce: A fresh id, so a second override of the same run is adopted under a new key.
    """
    return short_hash(KEY_SEPARATOR.join((OVERRIDE_STAGE, run_key, str(run_id), str(nonce))))


class NewEnsembleOverride(BaseModel):
    """Bruno's choice among a run's kept candidates, before the store dates it.

    Attributes:
        application_id: The Application of the Offer the run is of.
        offer_id: The Offer.
        ensemble_run_id: The stored run whose candidate he chose.
        from_adapter: The Judge's winner he overrules; ``None`` when the Judge gave no decision.
        to_adapter: The adapter he chose: a kept candidate of the run.
        adaptation_run_key: The run key of the adaptation adopting the choice.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    application_id: UUID
    offer_id: UUID
    ensemble_run_id: UUID
    from_adapter: EnsembleAdapter | None = None
    to_adapter: EnsembleAdapter
    adaptation_run_key: str = Field(pattern=_KEY_PATTERN)

    @property
    def overrules(self) -> bool:
        """Whether the choice differs from a Judge's pick: never without one."""
        return self.from_adapter is not None and self.to_adapter is not self.from_adapter

    @property
    def unjudged(self) -> bool:
        """Whether the run had no Judge winner to overrule."""
        return self.from_adapter is None


class EnsembleOverride(NewEnsembleOverride):
    """A stored override.

    Attributes:
        id: Its id (UUIDv7, so the latest of a run is the highest).
        chosen_at: When it was stored, UTC, ISO 8601.
    """

    id: UUID
    chosen_at: str
