"""The cost meter's read, behind the first-run gate (story 2.7).

``GET /api/cost`` answers the month's spend, the monthly cap and the meter state,
``{month, spent_micro_eur, cap_micro_eur, state}``, money in integer micro-euros. The spend is
read like the ``cost`` command reads it: the ledger's breakdown of the current UTC month,
summed. The cap is the loaded pricing's. The state is computed here (AD-17): ``blocked`` when
the gateway's meter refused a hosted call this month, then ``at_cap``, ``approaching`` and
``ok`` by the ratios of :func:`propulse.domain.cost.meter_state`; the frontend computes no
threshold.

Errors use the ``{ok, data, error, meta}`` envelope: ``store_unavailable`` (500) when the ledger
cannot be read and, for anything unexpected, ``cost_unreadable`` (500), recorded as
``api.request_failed`` by type name. The ledger, the cap and the meter's refusal record are
injected by the composition root, so this ring never imports an adapter.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Protocol

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from propulse.api.common import (
    HTTP_ERROR,
    STORE_FAILED,
    STORE_UNAVAILABLE,
    error_responses,
    failure,
    ok,
    report_failure,
)
from propulse.api.envelope import Envelope
from propulse.domain.cost import CostReading, meter_state, month_of
from propulse.ports.cost import CostLedger
from propulse.ports.errors import StoreError

COST_PATH: Final = "/api/cost"
COST_UNREADABLE: Final = "cost_unreadable"
COST_UNREADABLE_MESSAGE: Final = "the month's spend could not be read: check the app's output"


class RefusalRecord(Protocol):
    """Whether the gateway refused a hosted call in a month; the gateway's meter has it."""

    def blocked(self, month: str | None = None) -> bool:
        """Whether the latest reservation attempt in ``month`` was refused by the cap."""
        ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class CostSource:
    """What the cost read needs.

    Attributes:
        ledger: The cost ledger, read for the month's breakdown.
        cap_micro_eur: The loaded pricing's monthly cap.
        refusals: The gateway meter's refusal record.
        now: The wall clock, timezone-aware; it decides the UTC month.
    """

    ledger: CostLedger
    cap_micro_eur: int
    refusals: RefusalRecord
    now: Callable[[], datetime] = field(default=_utc_now)

    def reading(self) -> CostReading:
        """The current month's spend, the cap and the meter state.

        Raises:
            StoreError: The ledger could not be read.
        """
        month = month_of(self.now())
        spent = sum(line.cost_micro_eur for line in self.ledger.breakdown(month))
        return CostReading(
            month=month,
            spent_micro_eur=spent,
            cap_micro_eur=self.cap_micro_eur,
            state=meter_state(spent, self.cap_micro_eur, blocked=self.refusals.blocked(month)),
        )


class CostEnvelope(Envelope[CostReading]):
    """The envelope of ``GET /api/cost``."""


ERROR_RESPONSES: Final = error_responses(HTTP_ERROR)


def build_cost_router(source: CostSource) -> APIRouter:
    """Build the cost route around ``source``; the blocking read runs in the thread pool."""
    router = APIRouter()

    @router.get(COST_PATH, response_model=CostEnvelope, responses=ERROR_RESPONSES)
    def cost() -> JSONResponse:
        try:
            reading = source.reading()
        except StoreError:
            return failure(STORE_UNAVAILABLE, STORE_FAILED, HTTP_ERROR)
        except Exception as err:  # every failure becomes an envelope; none leaks a message
            report_failure(COST_UNREADABLE, err)
            return failure(COST_UNREADABLE, COST_UNREADABLE_MESSAGE, HTTP_ERROR)
        return ok(reading.model_dump(mode="json"))

    return router
