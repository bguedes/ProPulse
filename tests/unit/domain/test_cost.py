"""The pure money arithmetic: projection rounds up, actual rounds to nearest, months are UTC."""

import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from propulse.domain.cost import (
    MICRO_PER_EUR,
    PROJECTION_INPUT_HEADROOM,
    CostEntry,
    CostReading,
    MeterState,
    ModelRates,
    MonthSpend,
    RoleSpend,
    TokenUsage,
    actual_cost,
    eur_to_micro,
    format_eur,
    meter_state,
    month_of,
    percent_of,
    project_cost,
)

RATES = ModelRates(
    input_per_mtok=Decimal(5),
    output_per_mtok=Decimal(25),
    cache_read_per_mtok=Decimal("0.5"),
    cache_write_per_mtok=Decimal("6.25"),
)
EUR_PER_USD = Decimal("0.86")


def test_a_projection_prices_headroom_input_at_the_cache_write_rate_and_all_output() -> None:
    projected = project_cost(RATES, EUR_PER_USD, 2000, 16000)

    grown_input = 2000 * PROJECTION_INPUT_HEADROOM
    assert Decimal("1.05") == PROJECTION_INPUT_HEADROOM
    assert projected == math.ceil((grown_input * Decimal("6.25") + 16000 * 25) * EUR_PER_USD)


def test_the_input_rate_is_the_higher_of_input_and_cache_write() -> None:
    cheap_writes = RATES.model_copy(update={"cache_write_per_mtok": Decimal(1)})

    assert project_cost(cheap_writes, Decimal(1), 1000, 0) == 1000 * PROJECTION_INPUT_HEADROOM * 5


def test_a_projection_bounds_a_request_that_writes_its_whole_input_to_the_cache() -> None:
    counted = 2000
    billed = TokenUsage(cache_write_tokens=counted, output_tokens=16000)

    assert project_cost(RATES, EUR_PER_USD, counted, 16000) >= actual_cost(
        RATES, EUR_PER_USD, billed
    )


def test_a_projection_rounds_up() -> None:
    rates = ModelRates(
        input_per_mtok=Decimal("0.001"),
        output_per_mtok=Decimal(0),
        cache_read_per_mtok=Decimal(0),
        cache_write_per_mtok=Decimal(0),
    )

    assert project_cost(rates, Decimal(1), 1, 0) == 1  # 0.00105 micro-euro rounds up to 1


def test_a_projection_refuses_negative_counts() -> None:
    with pytest.raises(ValueError, match="negative"):
        project_cost(RATES, EUR_PER_USD, -1, 10)


def test_an_actual_cost_rounds_to_the_nearest_half_up() -> None:
    rates = ModelRates(
        input_per_mtok=Decimal("0.5"),
        output_per_mtok=Decimal("0.4"),
        cache_read_per_mtok=Decimal(0),
        cache_write_per_mtok=Decimal(0),
    )

    assert actual_cost(rates, Decimal(1), TokenUsage(input_tokens=1)) == 1  # 0.5 -> 1
    assert actual_cost(rates, Decimal(1), TokenUsage(output_tokens=1)) == 0  # 0.4 -> 0


def test_an_actual_cost_prices_the_cache_tokens_at_their_own_rates() -> None:
    usage = TokenUsage(
        input_tokens=100, output_tokens=10, cache_read_tokens=1000, cache_write_tokens=40
    )

    expected = (100 * 5 + 10 * 25 + Decimal(1000) * Decimal("0.5") + 40 * Decimal("6.25")) * (
        EUR_PER_USD
    )
    assert actual_cost(RATES, EUR_PER_USD, usage) == round(expected)
    assert usage.total_input_tokens == 1140


def test_the_actual_cost_is_not_the_projection() -> None:
    usage = TokenUsage(input_tokens=7000, output_tokens=4000)

    assert actual_cost(RATES, EUR_PER_USD, usage) < project_cost(RATES, EUR_PER_USD, 7000, 16000)


@pytest.mark.parametrize(
    ("micro", "shown"),
    [(0, "€0.00"), (9_800_000, "€9.80"), (4_995_000, "€5.00"), (4_994_999, "€4.99")],
)
def test_amounts_render_in_euros_to_the_cent(micro: int, shown: str) -> None:
    assert format_eur(micro) == shown


def test_eur_converts_to_micro_euros() -> None:
    assert eur_to_micro(Decimal(10)) == 10 * MICRO_PER_EUR
    assert eur_to_micro(Decimal("0.0000005")) == 1


def test_the_month_is_utc() -> None:
    berlin = timezone(timedelta(hours=2))

    assert month_of(datetime(2026, 10, 1, 1, 0, tzinfo=berlin)) == "2026-09"
    assert month_of(datetime(2026, 9, 1, 0, 0, tzinfo=UTC)) == "2026-09"


def test_a_naive_moment_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone"):
        month_of(datetime(2026, 9, 1))  # noqa: DTZ001 - naive on purpose


@pytest.mark.parametrize(
    ("spent", "cap", "percent"), [(0, 10, 0), (2_340_000, 10_000_000, 23), (5, 0, 0), (10, 10, 100)]
)
def test_the_percentage_rounds_down(spent: int, cap: int, percent: int) -> None:
    assert percent_of(spent, cap) == percent
    assert MonthSpend(month="2026-09", spent_micro_eur=spent, cap_micro_eur=cap).percent == percent


@pytest.mark.parametrize("month", ["2026-9", "2026-13", "26-09", "2026-00"])
def test_a_ledger_entry_needs_a_yyyy_mm_month(month: str) -> None:
    with pytest.raises(ValidationError):
        CostEntry(occurred_at=datetime(2026, 9, 1, tzinfo=UTC), month=month, role="SCORER")


def test_money_is_never_a_float_or_negative() -> None:
    moment = datetime(2026, 9, 1, tzinfo=UTC)
    with pytest.raises(ValidationError):
        CostEntry(occurred_at=moment, month="2026-09", role="SCORER", cost_micro_eur=1.5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        CostEntry(occurred_at=moment, month="2026-09", role="SCORER", cost_micro_eur=-1)
    with pytest.raises(ValidationError):
        RoleSpend(role="X", calls=1, input_tokens=0, output_tokens=0, cost_micro_eur=-1)


@pytest.mark.parametrize("key", ["ABCDEF0123456789", "0123", "٠١٢٣٤٥٦٧٨٩abcdef"])
def test_run_keys_are_16_lowercase_ascii_hex(key: str) -> None:
    moment = datetime(2026, 9, 1, tzinfo=UTC)
    with pytest.raises(ValidationError):
        CostEntry(occurred_at=moment, month="2026-09", role="SCORER", run_key=key)
    with pytest.raises(ValidationError):
        CostEntry(occurred_at=moment, month="2026-09", role="SCORER", cache_hit_of=key)


def test_the_month_pattern_is_ascii_only() -> None:
    with pytest.raises(ValidationError):
        CostEntry(occurred_at=datetime(2026, 9, 1, tzinfo=UTC), month="٢٠٢٦-09", role="SCORER")


def test_an_entry_is_not_estimated_by_default() -> None:
    entry = CostEntry(occurred_at=datetime(2026, 9, 1, tzinfo=UTC), month="2026-09", role="X")

    assert entry.estimated is False


# The cost meter's state (story 2.7): blocked first, then the DESIGN.md ratios 1.0 and 0.7.
CAP_10 = 10 * MICRO_PER_EUR


@pytest.mark.parametrize(
    ("spent", "expected"),
    [
        (0, MeterState.OK),
        (6_999_999, MeterState.OK),
        (6_999_000, MeterState.OK),
        (7_000_000, MeterState.APPROACHING),
        (9_999_000, MeterState.APPROACHING),
        (9_999_999, MeterState.APPROACHING),
        (10_000_000, MeterState.AT_CAP),
        (12_000_000, MeterState.AT_CAP),
    ],
)
def test_the_meter_state_follows_the_ratios_at_their_boundaries(
    spent: int, expected: MeterState
) -> None:
    assert meter_state(spent, CAP_10, blocked=False) is expected


@pytest.mark.parametrize("spent", [0, 7_000_000, 10_000_000])
def test_a_blocked_month_reads_blocked_whatever_the_spend(spent: int) -> None:
    assert meter_state(spent, CAP_10, blocked=True) is MeterState.BLOCKED


def test_a_zero_cap_reads_at_cap() -> None:
    assert meter_state(0, 0, blocked=False) is MeterState.AT_CAP


def test_a_reading_carries_the_state_on_the_wire() -> None:
    reading = CostReading(
        month="2026-09", spent_micro_eur=2_340_000, cap_micro_eur=CAP_10, state=MeterState.OK
    )

    assert reading.model_dump(mode="json") == {
        "month": "2026-09",
        "spent_micro_eur": 2_340_000,
        "cap_micro_eur": CAP_10,
        "state": "ok",
    }
