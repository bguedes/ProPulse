"""The cost projection of planned calls (story 4.6): the gateway's pricing, no model called.

Each planned call is an upper bound over its role's whole fallback chain in
``config/models.toml``: every hosted row of the chain is sized with the gateway's own byte
estimator (:func:`~propulse.adapters.llm.openai_compatible_provider.byte_estimate`, over the
body an OpenAI-compatible endpoint would receive, or the same estimator over an equivalent body
for an Anthropic row, whose exact count would be a network call), projected as the gateway's
meter projects one request (:func:`~propulse.domain.cost.project_cost`), times every attempt
the row allows (``1 + max_retries``); the call costs the most expensive of them. A chain wholly
on local models projects 0, as a local request is never counted or blocked. The month's spend is
the ledger's, for the current UTC month. Nothing is reserved and nothing is sent: the gateway
still checks the cap before each hosted request of the run itself.

Without pricing, a plan reaching a hosted row cannot be projected:
:class:`~propulse.ports.errors.EstimateUnavailable`. :meth:`CostProjection.all_local` needs no
pricing.
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from propulse.adapters.llm.openai_chat import response_format
from propulse.adapters.llm.openai_compatible_provider import byte_estimate, request_body
from propulse.config.models import ModelConfig, ModelRow
from propulse.config.pricing import Pricing
from propulse.domain.cost import month_of, project_cost
from propulse.domain.ensemble_estimate import PlannedCall
from propulse.domain.llm import Provider
from propulse.ports.cost import CostLedger
from propulse.ports.errors import EstimateUnavailable

NO_PRICING = "no pricing is loaded, so a run reaching a hosted model cannot be projected"


def _utc_now() -> datetime:
    return datetime.now(UTC)


class CostProjection:
    """Projects planned calls on the routing and the pricing; reads the month from the ledger."""

    def __init__(
        self,
        config: ModelConfig,
        pricing: Pricing | None,
        ledger: CostLedger,
        *,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        """Bind the projection.

        Args:
            config: The validated routing: each role's fallback chain, and the endpoints.
            pricing: The pinned rates and the monthly cap; ``None`` when none is loaded.
            ledger: The cost ledger, for the month's spend.
            now: The wall clock, timezone-aware; it decides the UTC month.
        """
        self._config = config
        self._pricing = pricing
        self._ledger = ledger
        self._now = now

    @property
    def cap_micro_eur(self) -> int:
        """The monthly cap, in micro-euros.

        Raises:
            EstimateUnavailable: No pricing is loaded.
        """
        return self._require_pricing().cap_micro_eur

    def all_local(self, calls: Sequence[PlannedCall]) -> bool:
        """Whether every call's whole fallback chain runs on local models."""
        return all(row.provider.is_local for call in calls for row in self._config.chain(call.role))

    def projected_cost(self, calls: Sequence[PlannedCall]) -> int:
        """The sum, over the calls, of the most expensive hosted row of each call's chain.

        Raises:
            EstimateUnavailable: A chain reaches a hosted row and no pricing is loaded.
            PricingError: A hosted row's model has no rates.
        """
        return sum(self._call_cost(call) for call in calls)

    def month_to_date(self) -> int:
        """What the current UTC month has spent, in micro-euros.

        Raises:
            StoreError: The ledger could not be read.
        """
        return self._ledger.month_to_date(month_of(self._now()))

    def _call_cost(self, call: PlannedCall) -> int:
        hosted = [row for row in self._config.chain(call.role) if not row.provider.is_local]
        if not hosted:
            return 0
        pricing = self._require_pricing()
        return max(self._row_cost(pricing, row, call) for row in hosted)

    def _row_cost(self, pricing: Pricing, row: ModelRow, call: PlannedCall) -> int:
        tokens = byte_estimate(self._body(row, call))
        once = project_cost(
            pricing.rates(row.price_key), pricing.eur_per_usd, tokens, row.max_output_tokens
        )
        return once * (1 + row.max_retries)

    def _body(self, row: ModelRow, call: PlannedCall) -> dict[str, object]:
        """The body the gateway's estimator sizes for ``row``: the endpoint's own when declared."""
        endpoint = self._config.endpoints.get(row.endpoint or "")
        if row.provider is Provider.OPENAI_COMPATIBLE and endpoint is not None:
            return request_body(endpoint, row, call.messages, call.schema)
        return {
            "model": row.model,
            "messages": [message.model_dump() for message in call.messages],
            "max_tokens": row.max_output_tokens,
            "response_format": response_format(call.schema),
        }

    def _require_pricing(self) -> Pricing:
        if self._pricing is None:
            raise EstimateUnavailable(NO_PRICING)
        return self._pricing
