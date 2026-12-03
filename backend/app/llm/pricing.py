"""Model prices and cost estimation.

Prices are USD per million tokens. `Usage` counts are disjoint: `input_tokens` is the
uncached part of the prompt, `cache_read_tokens` and `cache_write_tokens` are billed at
their own rates, so a prompt's size is the sum of the three.

Override or extend the table with `LLM_PRICING_JSON`, a JSON object keyed by model id:

    LLM_PRICING_JSON={"my-model": {"input": 0.5, "output": 1.5, "cache_read": 0.05}}

Missing rates default to the input rate for cache fields, which never undercounts.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any

from app.contracts.domain import Usage

PER_MILLION = 1_000_000


class PricingConfigError(ValueError):
    """LLM_PRICING_JSON is not a valid price table."""


@dataclass(frozen=True)
class ModelPrice:
    input: float
    output: float
    cache_read: float
    cache_write: float


# Anthropic list prices, cache writes at the 5 minute rate. Claude Haiku 5.5 has a second,
# higher rate card for prompts above 100K tokens, far beyond what a support turn sends.
# OpenAI list prices for the short context rate card, cache writes at the 30 minute rate.
DEFAULT_PRICES: dict[str, ModelPrice] = {
    "claude-sonnet-5-5": ModelPrice(input=2.00, output=10.00, cache_read=0.10, cache_write=2.50),
    "claude-haiku-5-5": ModelPrice(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
    "claude-opus-5-5": ModelPrice(input=4.00, output=20.00, cache_read=0.20, cache_write=5.00),
    "gpt-5.6-terra": ModelPrice(input=2.00, output=12.00, cache_read=0.20, cache_write=2.50),
    "gpt-6-luna": ModelPrice(input=0.10, output=0.50, cache_read=0.01, cache_write=0.125),
}

FREE = ModelPrice(input=0.0, output=0.0, cache_read=0.0, cache_write=0.0)


class PriceTable:
    """Price lookup. Unknown models cost nothing and are reported as unpriced."""

    def __init__(
        self,
        prices: dict[str, ModelPrice] | None = None,
        *,
        free_models: frozenset[str] = frozenset(),
    ) -> None:
        self._prices = dict(DEFAULT_PRICES if prices is None else prices)
        self._prices.update(dict.fromkeys(free_models, FREE))

    @classmethod
    def from_json(cls, raw: str | None, *, free_models: frozenset[str] = frozenset()) -> PriceTable:
        """Defaults merged with the overrides in `raw` (the LLM_PRICING_JSON value)."""
        prices = dict(DEFAULT_PRICES)
        if raw:
            prices.update(_parse_overrides(raw))
        return cls(prices, free_models=free_models)

    def price_for(self, model: str) -> ModelPrice | None:
        return self._prices.get(model)

    def is_priced(self, model: str) -> bool:
        return model in self._prices

    def estimate_cost(self, model: str, usage: Usage) -> float:
        price = self._prices.get(model)
        if price is None:
            return 0.0
        total = (
            usage.input_tokens * price.input
            + usage.output_tokens * price.output
            + usage.cache_read_tokens * price.cache_read
            + usage.cache_write_tokens * price.cache_write
        )
        return round(total / PER_MILLION, 8)

    def describe(self, models: list[str]) -> dict[str, Any]:
        """Rates for `models`, with the ones that have no price listed separately."""
        return {
            "unit": "USD per 1M tokens",
            "models": {
                model: {**asdict(self._prices[model]), "priced": True}
                if model in self._prices
                else {"priced": False}
                for model in models
            },
            "unpriced_models": [model for model in models if model not in self._prices],
        }


def estimate_cost(model: str, usage: Usage, table: PriceTable | None = None) -> float:
    """Cost in USD of one call. Unknown models cost 0."""
    return (table or PriceTable()).estimate_cost(model, usage)


def _parse_overrides(raw: str) -> dict[str, ModelPrice]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PricingConfigError(f"LLM_PRICING_JSON is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise PricingConfigError("LLM_PRICING_JSON must be a JSON object keyed by model id")
    return {str(model): _parse_price(str(model), entry) for model, entry in data.items()}


def _parse_price(model: str, entry: object) -> ModelPrice:
    if not isinstance(entry, dict):
        raise PricingConfigError(f"LLM_PRICING_JSON entry for {model!r} must be an object")
    unknown = set(entry) - {"input", "output", "cache_read", "cache_write"}
    if unknown:
        raise PricingConfigError(
            f"LLM_PRICING_JSON entry for {model!r} has unknown keys: {sorted(unknown)}"
        )
    try:
        rate_in = _rate(entry["input"])
        rate_out = _rate(entry["output"])
        return ModelPrice(
            input=rate_in,
            output=rate_out,
            cache_read=_rate(entry.get("cache_read", rate_in)),
            cache_write=_rate(entry.get("cache_write", rate_in)),
        )
    except KeyError as exc:
        raise PricingConfigError(
            f"LLM_PRICING_JSON entry for {model!r} needs 'input' and 'output' rates"
        ) from exc
    except (TypeError, ValueError) as exc:
        raise PricingConfigError(
            f"LLM_PRICING_JSON entry for {model!r} has a rate that is not a non-negative number"
        ) from exc


def _rate(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError("rate must be a number")
    if value < 0:
        raise ValueError("rate must not be negative")
    return float(value)
