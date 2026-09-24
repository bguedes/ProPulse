"""The pricing file, ``pricing.toml``: strict loading and validation at boot (AD-4).

It pins ``eur_per_usd``, the ``monthly_cap_eur`` (10 when absent) and one
``[models."<model>"]`` table of USD rates per million tokens for each hosted model, keyed
``"<endpoint>:<model>"`` for an ``openai_compatible`` row. Numbers are read as
:class:`~decimal.Decimal`, never as floats. An anthropic table needs all four rates; on an
``"<endpoint>:<model>"`` key the two cache rates default to the input rate. Every
hosted row of ``models.toml`` must have a table (:meth:`Pricing.require_models`). Loading
fails on the first problem with a :class:`PricingError`, a :class:`ModelConfigError` so boot
exits 5 on it too, whose one-line message names the key or model and the fix.
"""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Final

from pydantic import ValidationError

from propulse.config.models import ModelConfig, ModelConfigError
from propulse.domain.cost import ModelRates, eur_to_micro

DEFAULT_PRICING_PATH: Final = Path(__file__).with_name("pricing.toml")
EUR_PER_USD: Final = "eur_per_usd"
MONTHLY_CAP: Final = "monthly_cap_eur"
MODELS_TABLE: Final = "models"
DEFAULT_MONTHLY_CAP_EUR: Final = Decimal(10)
ENDPOINT_SEPARATOR: Final = ":"
INPUT_RATE: Final = "input_per_mtok"
CACHE_READ_RATE: Final = "cache_read_per_mtok"
CACHE_WRITE_RATE: Final = "cache_write_per_mtok"
_TOP_LEVEL: Final = frozenset({EUR_PER_USD, MONTHLY_CAP, MODELS_TABLE})


class PricingError(ModelConfigError):
    """``pricing.toml`` is not valid, or lacks a model; the message is one remedy line."""


@dataclass(frozen=True)
class Pricing:
    """The validated pricing.

    Attributes:
        eur_per_usd: The pinned exchange rate.
        cap_micro_eur: The monthly cap, in micro-euros.
        models: Each priced model's rates, by model name, read-only.
    """

    eur_per_usd: Decimal
    cap_micro_eur: int
    models: Mapping[str, ModelRates]

    def rates(self, model: str) -> ModelRates:
        """The rates of ``model`` (a row's ``price_key``); :meth:`require_models` checks them.

        Raises:
            PricingError: ``model`` has no rates.
        """
        try:
            return self.models[model]
        except KeyError:
            raise PricingError(_missing(model)) from None

    def require_models(self, config: ModelConfig) -> None:
        """Require a pricing table for every hosted row in ``config``.

        Raises:
            PricingError: A hosted row's model has no table; the message names the row.
        """
        for row in config.hosted_rows():
            if row.price_key not in self.models:
                raise PricingError(_missing(row.price_key, row.name))


def _missing(model: str, row: str | None = None) -> str:
    where = "its hosted row" if row is None else f"[roles.{row}]"
    return (
        f'pricing.toml: model {model!r} has no [models."{model}"] table: add its rates, '
        f"or change {where} in models.toml"
    )


def _fail(path: Path, message: str) -> PricingError:
    return PricingError(f"{path.name}: {message}")


def _read(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle, parse_float=Decimal)
    except OSError as err:
        raise _fail(path, f"could not be read ({type(err).__name__}): restore the file") from None
    except tomllib.TOMLDecodeError:
        raise _fail(path, "is not valid TOML: fix its syntax") from None
    except UnicodeDecodeError:
        raise _fail(path, "is not UTF-8 text: save it as UTF-8") from None


def _number(path: Path, where: str, value: object) -> Decimal:
    """Accept an integer or a decimal number, never a boolean or a string."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise _fail(path, f"{where} must be a number")
    number = Decimal(value)
    if not number.is_finite():
        raise _fail(path, f"{where} must be a finite number")
    return number


def _rates(path: Path, model: str, raw: object) -> ModelRates:
    where = f'[models."{model}"]'
    if not isinstance(raw, dict):
        raise _fail(path, f"{where} must be a table of rates")
    unknown = sorted(set(raw) - set(ModelRates.model_fields))
    if unknown:
        raise _fail(path, f"{where} has the unknown key {unknown[0]!r}: remove it")
    numbers = {key: _number(path, f"{where} key {key!r}", value) for key, value in raw.items()}
    if ENDPOINT_SEPARATOR in model and INPUT_RATE in numbers:  # no prompt-cache prices
        numbers = {
            CACHE_READ_RATE: numbers[INPUT_RATE],
            CACHE_WRITE_RATE: numbers[INPUT_RATE],
            **numbers,
        }
    try:
        return ModelRates.model_validate(numbers)
    except ValidationError as err:
        first = err.errors(include_input=False, include_url=False)[0]
        key = ".".join(str(part) for part in first["loc"]) or "?"
        problem = "is required" if first["type"] == "missing" else "is not valid"
        raise _fail(path, f"{where} key {key!r} {problem}: {first['msg']}") from None


def load_pricing(path: Path = DEFAULT_PRICING_PATH) -> Pricing:
    """Read and validate ``pricing.toml``.

    Args:
        path: The pricing file; the one shipped next to this module by default.

    Returns:
        The validated pricing.

    Raises:
        PricingError: The file is unreadable or invalid; the message names the key or model.
    """
    document = _read(path)
    unknown = sorted(set(document) - _TOP_LEVEL)
    if unknown:
        raise _fail(path, f"unknown top-level key {unknown[0]!r}: remove it")
    if EUR_PER_USD not in document:
        raise _fail(path, f"{EUR_PER_USD!r} is required: pin the USD to EUR rate")
    eur_per_usd = _number(path, repr(EUR_PER_USD), document[EUR_PER_USD])
    if eur_per_usd <= 0:
        raise _fail(path, f"{EUR_PER_USD!r} must be greater than 0")
    cap = _number(path, repr(MONTHLY_CAP), document.get(MONTHLY_CAP, DEFAULT_MONTHLY_CAP_EUR))
    if cap < 0:
        raise _fail(path, f"{MONTHLY_CAP!r} must not be negative")
    table = document.get(MODELS_TABLE, {})
    if not isinstance(table, dict):
        raise _fail(path, "[models] must hold one table per model")
    models = {name: _rates(path, name, raw) for name, raw in table.items()}
    return Pricing(
        eur_per_usd=eur_per_usd,
        cap_micro_eur=eur_to_micro(cap),
        models=MappingProxyType(models),
    )
