"""``GET /api/cost``: the month's spend, the cap and the server-computed meter state (story 2.7)."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from propulse import observability
from propulse.api.app import create_app
from propulse.api.common import STORE_UNAVAILABLE
from propulse.api.cost import COST_PATH, COST_UNREADABLE, CostSource
from propulse.domain.cost import RoleSpend
from propulse.ports.errors import StoreUnavailable
from tests.fixtures.cv.fakes import RecordingSink
from tests.unit.api.support import report_green

CAP = 10_000_000
NOW = datetime(2026, 9, 25, 7, 0, tzinfo=UTC)


class Ledger:
    """A breakdown per month; ``fail`` makes every read raise it."""

    def __init__(self, lines: dict[str, tuple[int, ...]] | None = None) -> None:
        self.lines = lines or {}
        self.fail: Exception | None = None
        self.reads: list[str] = []

    def month_to_date(self, month: str) -> int:
        raise AssertionError("the meter reads the breakdown, like the cost command")

    def record(self, entry: object) -> None:
        raise AssertionError("a read writes nothing")

    def record_cache_hit(self, role: str, run_key: str, original_run_key: str) -> None:
        raise AssertionError("a read writes nothing")

    def breakdown(self, month: str) -> tuple[RoleSpend, ...]:
        self.reads.append(month)
        if self.fail is not None:
            raise self.fail
        return tuple(
            RoleSpend(role="SCORER", calls=1, input_tokens=1, output_tokens=1, cost_micro_eur=c)
            for c in self.lines.get(month, ())
        )


class Refusals:
    """The months the gateway refused a call in."""

    def __init__(self, *months: str) -> None:
        self.months = set(months)
        self.asked: list[str | None] = []

    def blocked(self, month: str | None = None) -> bool:
        self.asked.append(month)
        return month in self.months


def _client(ledger: Ledger, refusals: Refusals | None = None, *, green: bool = True) -> TestClient:
    source = CostSource(ledger, CAP, refusals or Refusals(), now=lambda: NOW)
    return TestClient(create_app(lambda: report_green(green), cost=source))


@pytest.mark.parametrize(
    ("lines", "blocked", "spent", "state"),
    [
        ((), (), 0, "ok"),
        ((2_000_000, 340_000), (), 2_340_000, "ok"),
        ((7_000_000,), (), 7_000_000, "approaching"),
        ((10_000_000,), (), 10_000_000, "at_cap"),
        ((1_000_000,), ("2026-09",), 1_000_000, "blocked"),
        ((1_000_000,), ("2026-08",), 1_000_000, "ok"),
    ],
)
def test_the_reading_sums_this_months_breakdown_and_names_the_state(
    lines: tuple[int, ...], blocked: tuple[str, ...], spent: int, state: str
) -> None:
    ledger = Ledger({"2026-09": lines, "2026-08": (99_000_000,)})
    refusals = Refusals(*blocked)

    response = _client(ledger, refusals).get(COST_PATH)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "ok": True,
        "data": {
            "month": "2026-09",
            "spent_micro_eur": spent,
            "cap_micro_eur": CAP,
            "state": state,
        },
        "error": None,
        "meta": {},
    }
    assert ledger.reads == ["2026-09"]
    assert refusals.asked == ["2026-09"]


def test_the_route_sits_behind_the_gate() -> None:
    response = _client(Ledger(), green=False).get(COST_PATH)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "preconditions_failed"


def test_a_ledger_that_cannot_be_read_is_store_unavailable() -> None:
    ledger = Ledger()
    ledger.fail = StoreUnavailable("down")

    response = _client(ledger).get(COST_PATH)

    assert response.status_code == 500
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == STORE_UNAVAILABLE


def test_an_unexpected_failure_leaks_no_message() -> None:
    ledger = Ledger()
    ledger.fail = RuntimeError("secret path /data/x")
    sink = RecordingSink()
    observability.configure(sink)
    try:
        response = _client(ledger).get(COST_PATH)
    finally:
        observability.configure(None)

    assert response.status_code == 500
    assert response.json()["error"]["code"] == COST_UNREADABLE
    assert "secret" not in response.text
    assert sink.events() == ["api.request_failed"]


def test_without_a_source_there_is_no_cost_route() -> None:
    client = TestClient(create_app(lambda: report_green(True)))

    assert client.get(COST_PATH).status_code == 404


def test_the_default_clock_is_utc_now() -> None:
    source = CostSource(Ledger(), CAP, Refusals())

    assert source.now().tzinfo is UTC
