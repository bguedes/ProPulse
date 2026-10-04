"""What one Ensemble run would cost, projected before it runs (story 4.6); no model is called.

A run makes seven calls: three adapter calls, three claim-extractor calls (one per candidate's
gate) and one Judge call. Each is a :class:`PlannedCall`: its role, the messages it would send
and the schema it would ask for. The cost projector sizes each call as the gateway's estimator
sizes a request and prices it at the most expensive hosted row of its role's fallback chain,
every attempt that row allows counted; a chain wholly on local models projects 0.
:class:`EnsembleEstimate` sets the sum against what the month has spent and the monthly cap.
"""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

from propulse.domain.llm import ChatMessage, LlmRole


@dataclass(frozen=True, slots=True)
class PlannedCall:
    """One call an Ensemble run would make, before it is made.

    Attributes:
        role: The role the call is routed by.
        messages: The messages it would send.
        schema: The output schema it would ask for.
    """

    role: LlmRole
    messages: tuple[ChatMessage, ...]
    schema: type[BaseModel]


class EnsembleEstimate(BaseModel):
    """One Ensemble run's projected cost against the month's spend and the cap.

    Attributes:
        projected_micro_eur: The sum of every planned call's projection, an upper bound; 0
            when every call's chain runs on local models.
        spent_micro_eur: What the month has spent so far.
        cap_micro_eur: The monthly cap.
        local: Whether every planned call's whole fallback chain runs on local models.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    projected_micro_eur: int = Field(ge=0)
    spent_micro_eur: int = Field(ge=0)
    cap_micro_eur: int = Field(ge=0)
    local: bool = False

    @property
    def remaining_micro_eur(self) -> int:
        """What is left of the cap this month; never negative."""
        return max(0, self.cap_micro_eur - self.spent_micro_eur)

    @property
    def breaches_cap(self) -> bool:
        """Whether a hosted projection would take the month over its cap.

        A projection of 0 never breaches it: local calls are never blocked, whatever the spend.
        """
        projected = self.projected_micro_eur
        return projected > 0 and self.spent_micro_eur + projected > self.cap_micro_eur
