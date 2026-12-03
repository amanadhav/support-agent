from __future__ import annotations

import pytest

from app.contracts.domain import Usage
from app.llm.pricing import (
    DEFAULT_PRICES,
    ModelPrice,
    PriceTable,
    PricingConfigError,
    estimate_cost,
)


def test_cost_adds_each_token_class_at_its_own_rate() -> None:
    usage = Usage(
        input_tokens=1_200, output_tokens=300, cache_read_tokens=5_000, cache_write_tokens=800
    )

    cost = estimate_cost("claude-sonnet-5-5", usage)

    # 1200 * 2.00 + 300 * 10.00 + 5000 * 0.10 + 800 * 2.50 = 7900 per million
    assert cost == pytest.approx(0.0079)


def test_a_million_tokens_of_each_kind_costs_the_listed_rates() -> None:
    million = 1_000_000
    price = DEFAULT_PRICES["claude-haiku-5-5"]

    assert estimate_cost("claude-haiku-5-5", Usage(input_tokens=million)) == price.input
    assert estimate_cost("claude-haiku-5-5", Usage(output_tokens=million)) == price.output
    assert estimate_cost("claude-haiku-5-5", Usage(cache_read_tokens=million)) == price.cache_read
    assert estimate_cost("claude-haiku-5-5", Usage(cache_write_tokens=million)) == price.cache_write


def test_zero_usage_costs_nothing() -> None:
    assert estimate_cost("claude-sonnet-5-5", Usage()) == 0.0


def test_unknown_models_cost_zero_and_are_flagged_as_unpriced() -> None:
    table = PriceTable()

    assert table.estimate_cost("mystery-model", Usage(input_tokens=10_000)) == 0.0
    described = table.describe(["claude-sonnet-5-5", "mystery-model"])
    assert described["unpriced_models"] == ["mystery-model"]
    assert described["models"]["mystery-model"] == {"priced": False}
    assert described["models"]["claude-sonnet-5-5"] == {
        "input": 2.0,
        "output": 10.0,
        "cache_read": 0.1,
        "cache_write": 2.5,
        "priced": True,
    }


def test_every_default_model_is_priced_with_cache_reads_cheaper_than_input() -> None:
    assert {"claude-sonnet-5-5", "claude-haiku-5-5", "gpt-5.6-terra", "gpt-6-luna"} <= set(
        DEFAULT_PRICES
    )
    for price in DEFAULT_PRICES.values():
        assert 0 < price.cache_read < price.input < price.output
        assert price.cache_write >= price.input


def test_free_models_are_priced_at_zero_not_unpriced() -> None:
    table = PriceTable(free_models=frozenset({"mock-agent"}))

    assert table.is_priced("mock-agent")
    assert table.estimate_cost("mock-agent", Usage(input_tokens=5_000, output_tokens=900)) == 0.0
    assert table.describe(["mock-agent"])["unpriced_models"] == []


def test_overrides_replace_and_extend_the_defaults() -> None:
    raw = (
        '{"claude-sonnet-5-5": {"input": 1, "output": 2, "cache_read": 0.5, "cache_write": 1.5},'
        ' "llama-3.3-70b": {"input": 0.6, "output": 0.8}}'
    )

    table = PriceTable.from_json(raw)

    assert table.price_for("claude-sonnet-5-5") == ModelPrice(1.0, 2.0, 0.5, 1.5)
    # Cache rates default to the input rate, which never undercounts.
    assert table.price_for("llama-3.3-70b") == ModelPrice(0.6, 0.8, 0.6, 0.6)
    assert table.price_for("claude-haiku-5-5") == DEFAULT_PRICES["claude-haiku-5-5"]


def test_no_override_means_the_default_table() -> None:
    assert PriceTable.from_json(None).price_for("gpt-6-luna") == DEFAULT_PRICES["gpt-6-luna"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("{not json", "not valid JSON"),
        ("[1, 2]", "must be a JSON object"),
        ('{"m": 3}', "must be an object"),
        ('{"m": {"input": 1}}', "needs 'input' and 'output'"),
        ('{"m": {"input": "cheap", "output": 1}}', "not a non-negative number"),
        ('{"m": {"input": -1, "output": 1}}', "not a non-negative number"),
        ('{"m": {"input": true, "output": 1}}', "not a non-negative number"),
        ('{"m": {"input": 1, "output": 1, "cached": 0.1}}', "unknown keys"),
    ],
)
def test_malformed_overrides_are_rejected_with_a_clear_message(raw: str, expected: str) -> None:
    with pytest.raises(PricingConfigError, match=expected):
        PriceTable.from_json(raw)
