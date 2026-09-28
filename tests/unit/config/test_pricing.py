"""``pricing.toml``: the shipped pins, strict loading, and the coverage of anthropic models."""

from decimal import Decimal
from pathlib import Path

import pytest

from propulse.config.models import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    ModelConfig,
    ModelConfigError,
    ModelRow,
    load_model_config,
)
from propulse.config.pricing import (
    DEFAULT_PRICING_PATH,
    Pricing,
    PricingError,
    load_pricing,
)
from propulse.domain.cost import MICRO_PER_EUR

VALID = """
eur_per_usd = 0.9
monthly_cap_eur = 25.5

[models."claude-opus-5"]
input_per_mtok = 5
output_per_mtok = 25
cache_read_per_mtok = 0.5
cache_write_per_mtok = 6.25
"""


def load_pricing_from(tmp_path: Path, text: str) -> Pricing:
    path = tmp_path / "pricing.toml"
    path.write_text(text, encoding="utf-8")
    return load_pricing(path)


def _fails(tmp_path: Path, text: str, *names: str) -> str:
    with pytest.raises(PricingError) as caught:
        load_pricing_from(tmp_path, text)
    message = str(caught.value)
    assert "\n" not in message
    assert message.startswith("pricing.toml: ")
    for name in names:
        assert name in message
    return message


def test_the_shipped_pricing_pins_the_opus_rates_and_a_ten_euro_cap() -> None:
    pricing = load_pricing()

    assert pricing.cap_micro_eur == 10 * MICRO_PER_EUR
    assert pricing.eur_per_usd > 0
    rates = pricing.rates("claude-opus-5")
    assert (
        rates.input_per_mtok,
        rates.output_per_mtok,
        rates.cache_read_per_mtok,
        rates.cache_write_per_mtok,
    ) == (Decimal(5), Decimal(25), Decimal("0.5"), Decimal("6.25"))
    pricing.require_models(load_model_config())


def test_the_exchange_rate_carries_a_dated_comment() -> None:
    text = DEFAULT_PRICING_PATH.read_text(encoding="utf-8")
    before = text[: text.index("eur_per_usd =")]

    assert "Pinned 20" in before.splitlines()[-1]


def test_numbers_are_decimals_never_floats(tmp_path: Path) -> None:
    pricing = load_pricing_from(tmp_path, VALID)

    assert pricing.eur_per_usd == Decimal("0.9")
    assert isinstance(pricing.eur_per_usd, Decimal)
    assert pricing.cap_micro_eur == 25_500_000


def test_the_cap_defaults_to_ten_euros(tmp_path: Path) -> None:
    pricing = load_pricing_from(tmp_path, VALID.replace("monthly_cap_eur = 25.5\n", ""))

    assert pricing.cap_micro_eur == 10 * MICRO_PER_EUR


@pytest.mark.parametrize(
    ("text", "names"),
    [
        (VALID.replace("eur_per_usd = 0.9\n", ""), ("eur_per_usd", "required")),
        (VALID.replace("eur_per_usd = 0.9", "eur_per_usd = 0"), ("eur_per_usd",)),
        (VALID.replace("eur_per_usd = 0.9", 'eur_per_usd = "0.9"'), ("eur_per_usd", "number")),
        (VALID.replace("monthly_cap_eur = 25.5", "monthly_cap_eur = -1"), ("monthly_cap_eur",)),
        (VALID.replace("monthly_cap_eur = 25.5", "monthly_cap_eur = true"), ("monthly_cap_eur",)),
        (VALID + "surprise = 1\n", ("surprise",)),
        ("surprise = 1\n" + VALID, ("surprise",)),  # top level, before any table
        (VALID.replace("input_per_mtok = 5\n", ""), ("input_per_mtok", "required")),
        (VALID.replace("cache_write_per_mtok = 6.25\n", ""), ("cache_write_per_mtok",)),
        (VALID.replace("cache_read_per_mtok = 0.5\n", ""), ("cache_read_per_mtok",)),
        (VALID.replace("output_per_mtok = 25", "output_per_mtok = -25"), ("output_per_mtok",)),
        (VALID + "batch_per_mtok = 1\n", ("batch_per_mtok",)),
        (VALID.replace("eur_per_usd = 0.9", "eur_per_usd = inf"), ("finite",)),
        ("eur_per_usd = 1\nmodels = 3\n", ("[models]",)),
        ('eur_per_usd = 1\n[models]\n"claude-x" = 3\n', ("claude-x",)),
        ("eur_per_usd = [", ("TOML",)),
    ],
)
def test_every_invalid_file_names_the_key(
    tmp_path: Path, text: str, names: tuple[str, ...]
) -> None:
    _fails(tmp_path, text, *names)


def test_a_missing_file_names_the_remedy(tmp_path: Path) -> None:
    with pytest.raises(PricingError, match="restore the file"):
        load_pricing(tmp_path / "pricing.toml")


def test_a_non_utf8_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "pricing.toml"
    path.write_bytes(b"eur_per_usd = 1 # \xff\n")

    with pytest.raises(PricingError, match="UTF-8"):
        load_pricing(path)


def test_an_unpriced_anthropic_model_is_named(tmp_path: Path) -> None:
    pricing = load_pricing_from(tmp_path, VALID)
    base = load_model_config()
    rows = dict(base.rows)
    rows["JUDGE_CLOUD"] = rows["JUDGE_CLOUD"].model_copy(update={"model": "claude-next"})

    with pytest.raises(PricingError, match="claude-next") as caught:
        pricing.require_models(ModelConfig(rows=rows))
    assert isinstance(caught.value, ModelConfigError)
    with pytest.raises(PricingError, match="claude-next"):
        pricing.rates("claude-next")


def _endpoint_row(name: str = "SCORER") -> ModelRow:
    return ModelRow.model_validate(
        {
            "name": name,
            "provider": "openai_compatible",
            "endpoint": "openai",
            "model": "gpt-x",
            "timeout_s": 60,
            "max_retries": 1,
        }
    )


def test_the_cache_rates_default_to_the_input_rate(tmp_path: Path) -> None:
    text = 'eur_per_usd = 1\n[models."openai:gpt-x"]\ninput_per_mtok = 2\noutput_per_mtok = 8\n'

    rates = load_pricing_from(tmp_path, text).rates("openai:gpt-x")

    assert (rates.cache_read_per_mtok, rates.cache_write_per_mtok) == (Decimal(2), Decimal(2))


def test_an_unpriced_endpoint_model_names_its_key_and_row(tmp_path: Path) -> None:
    pricing = load_pricing_from(tmp_path, VALID)
    rows = {**load_model_config().rows, "SCORER": _endpoint_row()}

    with pytest.raises(PricingError) as caught:
        pricing.require_models(ModelConfig(rows=rows))
    assert "openai:gpt-x" in str(caught.value)
    assert "[roles.SCORER]" in str(caught.value)


def test_an_endpoint_model_is_priced_under_its_endpoint_key(tmp_path: Path) -> None:
    text = VALID + '[models."openai:gpt-x"]\ninput_per_mtok = 2\noutput_per_mtok = 8\n'
    pricing = load_pricing_from(tmp_path, text)
    rows = {**load_model_config().rows, "SCORER": _endpoint_row()}

    pricing.require_models(ModelConfig(rows=rows))
    assert _endpoint_row().price_key == "openai:gpt-x"


def test_local_models_need_no_pricing(tmp_path: Path) -> None:
    pricing = load_pricing_from(tmp_path, "eur_per_usd = 1\n")
    rows = {k: v for k, v in load_model_config().rows.items() if v.provider.is_local}
    assert rows
    rows_config = ModelConfig(rows=rows)

    pricing.require_models(rows_config)


# --------------------------------------------------------------------------- max_output_tokens


def test_the_cloud_row_ships_the_default_output_budget() -> None:
    row = load_model_config().rows["JUDGE_CLOUD"]

    assert row.max_output_tokens == DEFAULT_MAX_OUTPUT_TOKENS == 16000
