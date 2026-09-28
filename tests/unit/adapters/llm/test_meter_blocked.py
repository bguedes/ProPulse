"""The meter's refusal record (story 2.7): a refusal blocks its month until a reservation passes."""

from datetime import UTC, datetime

import pytest

from propulse.adapters.llm.metering import CostMeter
from propulse.config.pricing import load_pricing
from propulse.ports.errors import CostCapExceeded, LlmUnavailable
from tests.unit.adapters.llm.support import InMemoryLedger

PRICING = load_pricing()
CAP = PRICING.cap_micro_eur
SEPTEMBER = datetime(2026, 9, 23, 8, 0, tzinfo=UTC)
OCTOBER = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)


class Wall:
    """A settable wall clock."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment


def _meter(spent: int = 0) -> tuple[CostMeter, Wall]:
    wall = Wall(SEPTEMBER)
    return CostMeter(PRICING, InMemoryLedger({"2026-09": spent}), now=wall), wall


def _refuse(meter: CostMeter) -> None:
    with pytest.raises(CostCapExceeded), meter.reserve(1):
        pass


def test_a_fresh_meter_is_not_blocked() -> None:
    meter, _ = _meter()

    assert meter.blocked() is False
    assert meter.blocked("2026-09") is False


def test_a_refusal_blocks_its_month() -> None:
    meter, _ = _meter(spent=CAP)

    _refuse(meter)

    assert meter.blocked() is True
    assert meter.blocked("2026-09") is True
    assert meter.blocked("2026-08") is False


def test_a_later_reservation_in_the_same_month_clears_it() -> None:
    meter, _ = _meter(spent=CAP - 10)
    with pytest.raises(CostCapExceeded), meter.reserve(11):
        pass
    assert meter.blocked() is True

    with meter.reserve(10):
        pass

    assert meter.blocked() is False


def test_a_new_month_is_not_blocked_by_the_last_one() -> None:
    meter, wall = _meter(spent=CAP)
    _refuse(meter)

    wall.moment = OCTOBER

    assert meter.blocked() is False
    assert meter.blocked("2026-09") is True


def test_a_ledger_failure_neither_blocks_nor_clears() -> None:
    ledger = InMemoryLedger({"2026-09": CAP})
    meter = CostMeter(PRICING, ledger, now=lambda: SEPTEMBER)
    _refuse(meter)
    ledger.broken_reads = True

    with pytest.raises(LlmUnavailable), meter.reserve(1):
        pass

    assert meter.blocked() is True
