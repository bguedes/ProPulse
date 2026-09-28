"""A hosted configuration for boot tests: one ``acme`` endpoint that serves ``SCORER``.

Every other role stays on a local server. ``hosted_files`` writes the three configuration files
and returns them as ``entry.main`` keyword arguments.
"""

from pathlib import Path
from typing import Final

from propulse.domain.llm import LlmRole

ENDPOINT: Final = (
    '[endpoints.acme]\nname = "acme"\nbase_url = "{url}"\n'
    'structured_mode = "json_object"\nreasoning_style = "{style}"\n'
    'data_policy = "test only"\n'
)
LOCAL: Final = (
    '[roles.{name}]\nprovider = "lmstudio"\nmodel = "m"\ntimeout_s = 60\nmax_retries = 1\n'
    "temperature = 0.0\nseed = 42\n"
)
HOSTED: Final = (
    '[roles.SCORER]\nprovider = "openai_compatible"\nendpoint = "{endpoint}"\nmodel = "gpt-x"\n'
    "timeout_s = 60\nmax_retries = 1\n{effort}"
)
PRICED: Final = 'eur_per_usd = 1\n[models."acme:gpt-x"]\ninput_per_mtok = 1\noutput_per_mtok = 2\n'
KEY_VAR: Final = "PROPULSE_LLM_KEY_ACME"
SENTINEL: Final = "sk-sentinel-4f1d9a"  # a key that must never reach any output


def hosted_files(
    root: Path,
    *,
    url: str = "https://api.acme.test/v1",
    style: str = "reasoning_effort",
    endpoint: str = "acme",
    effort: str = "",
    pricing: str = PRICED,
) -> dict[str, Path]:
    """Write ``providers.toml``, ``models.toml`` and ``pricing.toml`` under ``root``.

    Every role but ``SCORER`` runs on a local LM Studio row; ``SCORER`` is routed to the
    hosted endpoint. Each keyword bends one part of the configuration so a test can make it
    unusable.

    Args:
        root: The directory the three files are written to.
        url: The endpoint's ``base_url``.
        style: The endpoint's ``reasoning_style``.
        endpoint: The endpoint name the ``SCORER`` row routes to.
        effort: Extra lines appended to the ``SCORER`` row, such as an ``effort`` setting.
        pricing: The whole ``pricing.toml`` content.

    Returns:
        The three paths, keyed as ``entry.main`` keyword arguments.
    """
    rows = [LOCAL.format(name=role.value) for role in LlmRole if role is not LlmRole.SCORER]
    rows.append(HOSTED.format(endpoint=endpoint, effort=effort))
    paths = {
        "providers_path": root / "providers.toml",
        "models_path": root / "models.toml",
        "pricing_path": root / "pricing.toml",
    }
    paths["providers_path"].write_text(ENDPOINT.format(url=url, style=style), encoding="utf-8")
    paths["models_path"].write_text("\n".join(rows), encoding="utf-8")
    paths["pricing_path"].write_text(pricing, encoding="utf-8")
    return paths
