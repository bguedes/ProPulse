"""Model spend in integer micro-euros: the pre-flight projection, the actual cost, the ledger entry.

All money is an ``int`` of micro-euros (1 EUR = 1 000 000). Rates are USD per million tokens,
so a token count times a rate times ``eur_per_usd`` is already micro-euros. The arithmetic is
done in :class:`~decimal.Decimal` and rounded once:

- a **projection** (the gate, AD-4) rounds **up**. It prices the counted input, grown by
  :data:`PROJECTION_INPUT_HEADROOM` because ``count_tokens`` is an estimate, at the higher of
  the input and cache-write rates, plus the whole output budget, so it bounds what one request
  can be billed;
- an **actual** cost (from the response usage) rounds to the **nearest** micro-euro, half up.

Months are UTC ``YYYY-MM`` strings: the slim image has no tz database, and a Europe/Paris
boundary would move spend by a few hours at most.
"""

import re
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from propulse.domain.llm import provider_label

MICRO_PER_EUR: Final = 1_000_000
MONTH_PATTERN: Final = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
RUN_KEY_PATTERN: Final = r"^[0-9a-f]{16}$"
PROJECTION_INPUT_HEADROOM: Final = Decimal("1.05")
"""The counted input tokens are grown by 5 % before pricing: ``count_tokens`` is an estimate."""
_CENT: Final = Decimal("0.01")

type NonNegativeInt = Annotated[StrictInt, Field(ge=0)]


class ModelRates(BaseModel):
    """One model's pinned USD rates, per million tokens.

    Attributes:
        input_per_mtok: Uncached input tokens.
        output_per_mtok: Output tokens, thinking included.
        cache_read_per_mtok: Input tokens read from the prompt cache.
        cache_write_per_mtok: Input tokens written to the prompt cache.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_per_mtok: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    output_per_mtok: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    cache_read_per_mtok: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    cache_write_per_mtok: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class TokenUsage(BaseModel):
    """What one provider request consumed, as the provider reported it.

    Attributes:
        input_tokens: Uncached input tokens.
        output_tokens: Output tokens, thinking included.
        cache_read_tokens: Input tokens read from the prompt cache.
        cache_write_tokens: Input tokens written to the prompt cache.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    cache_read_tokens: NonNegativeInt = 0
    cache_write_tokens: NonNegativeInt = 0

    @property
    def total_input_tokens(self) -> int:
        """Every input token, cached or not; what the ledger shows as input."""
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    def plus(self, other: "TokenUsage") -> "TokenUsage":
        """A new usage summing this one and ``other``, field by field."""
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
        )


def project_cost(
    rates: ModelRates, eur_per_usd: Decimal, input_tokens: int, max_output_tokens: int
) -> int:
    """The upper bound of one request's cost, in micro-euros, rounded up.

    The input is grown by :data:`PROJECTION_INPUT_HEADROOM` and priced at the higher of the
    input and cache-write rates; the whole ``max_output_tokens`` is priced at the output rate.
    So no single request can cost more than this (AD-4); the price is that a call near the cap
    is refused slightly early.

    Args:
        rates: The model's pinned rates.
        eur_per_usd: The pinned exchange rate.
        input_tokens: The counted input tokens.
        max_output_tokens: The row's ``max_output_tokens``, sent as ``max_tokens``.

    Returns:
        The projection in micro-euros.

    Raises:
        ValueError: A token count is negative.
    """
    if input_tokens < 0 or max_output_tokens < 0:
        raise ValueError("token counts must not be negative")
    input_rate = max(rates.input_per_mtok, rates.cache_write_per_mtok)
    usd_micro = (
        input_tokens * PROJECTION_INPUT_HEADROOM * input_rate
        + max_output_tokens * rates.output_per_mtok
    )
    return int((usd_micro * eur_per_usd).to_integral_value(rounding=ROUND_CEILING))


def actual_cost(rates: ModelRates, eur_per_usd: Decimal, usage: TokenUsage) -> int:
    """What one request cost, from its usage, in micro-euros rounded to the nearest.

    Args:
        rates: The model's pinned rates.
        eur_per_usd: The pinned exchange rate.
        usage: The response's usage.

    Returns:
        The cost in micro-euros.
    """
    usd_micro = (
        usage.input_tokens * rates.input_per_mtok
        + usage.output_tokens * rates.output_per_mtok
        + usage.cache_read_tokens * rates.cache_read_per_mtok
        + usage.cache_write_tokens * rates.cache_write_per_mtok
    )
    return int((usd_micro * eur_per_usd).to_integral_value(rounding=ROUND_HALF_UP))


def eur_to_micro(amount: Decimal) -> int:
    """Convert an EUR amount to micro-euros, rounded to the nearest."""
    return int((amount * MICRO_PER_EUR).to_integral_value(rounding=ROUND_HALF_UP))


def format_eur(micro_eur: int) -> str:
    """Render micro-euros as ``€x.xx``, rounded to the nearest cent, half up."""
    euros = (Decimal(micro_eur) / MICRO_PER_EUR).quantize(_CENT, rounding=ROUND_HALF_UP)
    return f"€{euros}"


def month_of(moment: datetime) -> str:
    """The UTC month of ``moment`` as ``YYYY-MM``.

    Raises:
        ValueError: ``moment`` is naive.
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("the moment must be timezone-aware")
    return moment.astimezone(UTC).strftime("%Y-%m")


def next_month_start(month: str) -> date:
    """The first day of the UTC month after ``month`` (``YYYY-MM``).

    Raises:
        ValueError: ``month`` is not ``YYYY-MM``.
    """
    if MONTH_PATTERN.fullmatch(month) is None:
        raise ValueError("the month must be YYYY-MM")
    year, number = (int(part) for part in month.split("-"))
    return date(year + 1, 1, 1) if number == 12 else date(year, number + 1, 1)


def percent_of(spent_micro_eur: int, cap_micro_eur: int) -> int:
    """How much of the cap is spent, as a whole percentage rounded down; 0 for a zero cap."""
    if cap_micro_eur <= 0:
        return 0
    return spent_micro_eur * 100 // cap_micro_eur


APPROACHING_RATIO: Final = Decimal("0.7")
"""From this share of the cap on, the meter reads ``approaching`` (DESIGN.md)."""
AT_CAP_RATIO: Final = Decimal("1.0")
"""From this share of the cap on, the meter reads ``at_cap`` (DESIGN.md)."""


class MeterState(StrEnum):
    """The cost meter's state, computed by the server (AD-17)."""

    OK = "ok"
    APPROACHING = "approaching"
    AT_CAP = "at_cap"
    BLOCKED = "blocked"


def meter_state(spent_micro_eur: int, cap_micro_eur: int, *, blocked: bool) -> MeterState:
    """The meter's state: ``blocked`` first, then ``at_cap``, ``approaching``, ``ok``.

    Args:
        spent_micro_eur: The month-to-date spend.
        cap_micro_eur: The monthly cap.
        blocked: The gateway refused a hosted call this month.

    Returns:
        ``blocked`` when ``blocked``; ``at_cap`` when the spend is at least the cap;
        ``approaching`` when it is at least 70 % of it; ``ok`` otherwise.
    """
    if blocked:
        return MeterState.BLOCKED
    spent = Decimal(spent_micro_eur)
    if spent >= cap_micro_eur * AT_CAP_RATIO:
        return MeterState.AT_CAP
    if spent >= cap_micro_eur * APPROACHING_RATIO:
        return MeterState.APPROACHING
    return MeterState.OK


class CostReading(BaseModel):
    """What the cost meter shows: the month's spend, the cap and the state.

    Attributes:
        month: The UTC month, ``YYYY-MM``.
        spent_micro_eur: The month-to-date spend.
        cap_micro_eur: The monthly cap.
        state: See :func:`meter_state`.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    month: str
    spent_micro_eur: NonNegativeInt
    cap_micro_eur: NonNegativeInt
    state: MeterState


class CostEntry(BaseModel):
    """One ``cost_ledger`` row: one provider request, or one stage-cache hit.

    Attributes:
        occurred_at: When the request completed, timezone-aware.
        month: Its UTC month, ``YYYY-MM``.
        role: The role the call was made for.
        provider: ``ollama``, ``lmstudio``, ``anthropic`` or ``openai_compatible``; ``None``
            for a cache hit.
        model: The provider's model name; ``None`` for a cache hit.
        endpoint: The ``providers.toml`` endpoint of an ``openai_compatible`` request;
            ``None`` otherwise, and on entries written before story 2.12.
        run_key: The caller's run key, if any.
        input_tokens: Every input token, cached or not.
        output_tokens: Output tokens, thinking included.
        cost_micro_eur: The actual cost; 0 for a local request or a cache hit.
        cache_hit_of: For a cache hit, the run key whose result was reused.
        estimated: ``True`` when the request was sent but reported no usage, so the
            projection was recorded in its place.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    occurred_at: datetime
    month: str
    role: Annotated[str, Field(min_length=1)]
    provider: str | None = None
    model: str | None = None
    endpoint: str | None = None
    run_key: Annotated[str, Field(pattern=RUN_KEY_PATTERN)] | None = None
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    cost_micro_eur: NonNegativeInt = 0
    cache_hit_of: Annotated[str, Field(pattern=RUN_KEY_PATTERN)] | None = None
    estimated: bool = False

    @field_validator("month")
    @classmethod
    def _month_is_yyyy_mm(cls, value: str) -> str:
        if MONTH_PATTERN.fullmatch(value) is None:
            raise ValueError("month must be YYYY-MM")
        return value


class Producer(BaseModel):
    """The provider and model a ledger row names: who produced a run (story 3.9A).

    Attributes:
        provider: ``ollama``, ``lmstudio``, ``anthropic`` or ``openai_compatible``.
        model: The provider's model name.
        endpoint: The ``providers.toml`` endpoint of an ``openai_compatible`` row; ``None``
            otherwise.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model: str
    endpoint: str | None = None


class RoleSpend(BaseModel):
    """One role's share of a month, on one provider and endpoint.

    Attributes:
        role: The role.
        provider: ``anthropic``, ``openai_compatible``, ``ollama`` or ``lmstudio``; ``None``
            for stage-cache hits.
        endpoint: The endpoint of ``openai_compatible`` entries; ``None`` otherwise.
        calls: How many ledger entries it has.
        input_tokens: Their input tokens.
        output_tokens: Their output tokens.
        cost_micro_eur: Their cost.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str
    provider: str | None = None
    endpoint: str | None = None
    calls: NonNegativeInt
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cost_micro_eur: NonNegativeInt


class ProviderSpend(BaseModel):
    """One provider's share of a month, every role together.

    Attributes:
        label: What :func:`provider_label` names it.
        calls: How many ledger entries it has.
        input_tokens: Their input tokens.
        output_tokens: Their output tokens.
        cost_micro_eur: Their cost.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    calls: NonNegativeInt
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cost_micro_eur: NonNegativeInt


class MonthSpend(BaseModel):
    """A month's spend against the cap, for the ``cost`` command.

    Attributes:
        month: ``YYYY-MM``.
        spent_micro_eur: The month-to-date total.
        cap_micro_eur: The monthly cap.
        roles: One line per role, provider and endpoint, by role name.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    month: str
    spent_micro_eur: NonNegativeInt
    cap_micro_eur: NonNegativeInt
    roles: tuple[RoleSpend, ...] = ()

    @property
    def percent(self) -> int:
        """The share of the cap spent, as a whole percentage rounded down."""
        return percent_of(self.spent_micro_eur, self.cap_micro_eur)

    def by_provider(self) -> tuple[ProviderSpend, ...]:
        """The same entries summed per :func:`provider_label`, by label; they sum to the month."""
        totals: dict[str, tuple[int, int, int, int]] = {}
        for line in self.roles:
            label = provider_label(line.provider, line.endpoint)
            calls, tokens_in, tokens_out, cost = totals.get(label, (0, 0, 0, 0))
            totals[label] = (
                calls + line.calls,
                tokens_in + line.input_tokens,
                tokens_out + line.output_tokens,
                cost + line.cost_micro_eur,
            )
        return tuple(
            ProviderSpend(
                label=label,
                calls=calls,
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                cost_micro_eur=cost,
            )
            for label, (calls, tokens_in, tokens_out, cost) in sorted(totals.items())
        )
