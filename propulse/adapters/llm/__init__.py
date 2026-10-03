"""LLM adapter: the gateway, its cost meter, and its local and hosted providers.

Imported only by ``propulse.main``. It calls model SDKs directly and never through a
LangChain model client, LangGraph, ``keyring``, ``playwright`` or ``companion``. It is the only
package allowed to import ``ollama``, ``anthropic`` or ``httpx2`` (contract 11).
"""

import os
from collections.abc import Mapping

import httpx
import httpx2

from propulse.adapters.llm.anthropic_provider import AnthropicProvider
from propulse.adapters.llm.gateway import Gateway, OnCall, ProviderClient
from propulse.adapters.llm.lmstudio_provider import LmStudioProvider
from propulse.adapters.llm.metering import CostMeter
from propulse.adapters.llm.ollama_provider import OllamaProvider
from propulse.adapters.llm.openai_compatible_provider import OpenAICompatibleProvider
from propulse.config.models import ModelConfig, load_model_config
from propulse.config.pricing import Pricing, load_pricing
from propulse.config.settings import Settings
from propulse.domain.llm import Provider
from propulse.ports.cost import CostLedger


def build_gateway(
    settings: Settings,
    config: ModelConfig | None = None,
    *,
    ledger: CostLedger,
    pricing: Pricing | None = None,
    ollama_transport: httpx.BaseTransport | None = None,
    lmstudio_transport: httpx.BaseTransport | None = None,
    anthropic_http_client: httpx2.Client | None = None,
    endpoint_transport: httpx.BaseTransport | None = None,
    environ: Mapping[str, str] | None = None,
    on_call: OnCall | None = None,
) -> Gateway:
    """Build the gateway ``main`` injects: Ollama, LM Studio, Anthropic and the endpoints.

    Ollama is called at ``OLLAMA_BASE_URL`` and LM Studio at ``LMSTUDIO_BASE_URL``. Each
    endpoint declared in ``providers.toml`` (carried by ``config``) gets one
    :class:`OpenAICompatibleProvider`, keyed by ``PROPULSE_LLM_KEY_<ENDPOINT>``.

    A hosted provider is disabled when its key is absent: Anthropic without
    ``PROPULSE_ANTHROPIC_API_KEY``, an endpoint without its variable. Nothing is called here.

    Args:
        settings: The settings, for the local servers' URLs and the optional Anthropic key.
        config: The validated routing; the shipped ``models.toml`` by default.
        ledger: The cost ledger the gateway reads before and appends to after each request.
        pricing: The validated pricing; the shipped ``pricing.toml`` by default.
        ollama_transport: The Ollama HTTP transport; the network by default, a fake in tests.
        lmstudio_transport: The LM Studio HTTP transport; the network by default, a fake in
            tests.
        anthropic_http_client: The Anthropic HTTP client; one that ignores proxy variables by
            default, a fake in tests.
        endpoint_transport: The endpoints' HTTP transport; the network by default, a fake in
            tests.
        environ: Where the endpoint keys are read; the process environment by default.
        on_call: Receives one record per call (story 4.8, the opt-in tracing); ``None`` by
            default.

    Returns:
        The gateway.

    Raises:
        ModelConfigError: ``config`` or ``pricing`` was not given and the shipped file is
            invalid, or a hosted model has no pricing (a ``PricingError``).
    """
    key = settings.anthropic_api_key
    cloud = AnthropicProvider(
        None if key is None else key.get_secret_value(), http_client=anthropic_http_client
    )
    providers: dict[Provider, ProviderClient] = {
        Provider.OLLAMA: OllamaProvider(settings.ollama_base_url, transport=ollama_transport),
        Provider.LMSTUDIO: LmStudioProvider(
            settings.lmstudio_base_url, transport=lmstudio_transport
        ),
        Provider.ANTHROPIC: cloud,
    }
    routing = load_model_config() if config is None else config
    rates = load_pricing() if pricing is None else pricing
    keys = os.environ if environ is None else environ
    endpoints: dict[str, ProviderClient] = {
        name: OpenAICompatibleProvider(
            endpoint, keys.get(endpoint.key_variable), transport=endpoint_transport
        )
        for name, endpoint in routing.endpoints.items()
    }
    return Gateway(
        routing,
        providers,
        endpoints=endpoints,
        pricing=rates,
        ledger=ledger,
        on_close=cloud.close,
        on_call=on_call,
    )


__all__ = [
    "AnthropicProvider",
    "CostMeter",
    "Gateway",
    "LmStudioProvider",
    "OllamaProvider",
    "OnCall",
    "OpenAICompatibleProvider",
    "ProviderClient",
    "build_gateway",
]
