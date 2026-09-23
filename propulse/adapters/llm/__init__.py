"""LLM adapter: the gateway and its local and cloud providers.

Imported only by ``propulse.main``. It calls model SDKs directly and never through a
LangChain model client, LangGraph, ``keyring``, ``playwright`` or ``companion``. It is the only
package allowed to import ``ollama``, ``anthropic`` or ``httpx2`` (contract 11).
"""

import httpx
import httpx2

from propulse.adapters.llm.anthropic_provider import AnthropicProvider
from propulse.adapters.llm.gateway import Gateway, ProviderClient
from propulse.adapters.llm.ollama_provider import OllamaProvider
from propulse.config.models import ModelConfig, load_model_config
from propulse.config.settings import Settings
from propulse.domain.llm import Provider


def build_gateway(
    settings: Settings,
    config: ModelConfig | None = None,
    *,
    ollama_transport: httpx.BaseTransport | None = None,
    anthropic_http_client: httpx2.Client | None = None,
) -> Gateway:
    """Build the gateway ``main`` injects: Ollama at ``OLLAMA_BASE_URL``, and Anthropic.

    The cloud provider is disabled when ``PROPULSE_ANTHROPIC_API_KEY`` is absent. Nothing is
    called here.

    Args:
        settings: The settings, for the Ollama URL and the optional cloud key.
        config: The validated routing; the shipped ``models.toml`` by default.
        ollama_transport: The Ollama HTTP transport; the network by default, a fake in tests.
        anthropic_http_client: The Anthropic HTTP client; the SDK's by default, a fake in tests.

    Returns:
        The gateway.

    Raises:
        ModelConfigError: ``config`` was not given and the shipped file is invalid.
    """
    key = settings.anthropic_api_key
    cloud = AnthropicProvider(
        None if key is None else key.get_secret_value(), http_client=anthropic_http_client
    )
    providers: dict[Provider, ProviderClient] = {
        Provider.OLLAMA: OllamaProvider(settings.ollama_base_url, transport=ollama_transport),
        Provider.ANTHROPIC: cloud,
    }
    routing = load_model_config() if config is None else config
    return Gateway(routing, providers, on_close=cloud.close)


__all__ = ["AnthropicProvider", "Gateway", "OllamaProvider", "ProviderClient", "build_gateway"]
