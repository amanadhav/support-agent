from __future__ import annotations

from app.llm.gateway import ResilientLLMGateway
from app.llm.policy import ResiliencePolicy
from app.llm.pricing import ModelPrice, PriceTable
from app.llm.providers.base import ModelMap

from .fakes import ScriptedProvider


def test_describe_reports_chain_models_pricing_and_resilience(clock, sleep) -> None:
    primary = ScriptedProvider()
    secondary = ScriptedProvider("secondary", models=ModelMap(agent="other", fast="other-fast"))
    prices = PriceTable(
        {
            "agent-model": ModelPrice(2.0, 10.0, 0.1, 2.5),
            "fast-model": ModelPrice(0.1, 0.5, 0.01, 0.125),
            "other": ModelPrice(1.0, 4.0, 0.5, 1.0),
        }
    )
    policy = ResiliencePolicy(max_retries=3, breaker_cooldown_s=45)
    gateway = ResilientLLMGateway(
        primary, fallback=secondary, policy=policy, prices=prices, clock=clock, sleep=sleep
    )

    described = gateway.describe()

    assert described["mock"] is False
    assert (described["provider"], described["fallback_provider"]) == ("primary", "secondary")
    assert described["models"] == {
        "agent": "agent-model",
        "fast": "fast-model",
        "agent_fallback": "backup-model",
    }
    assert described["chain"] == {
        "agent": ["primary/agent-model", "primary/backup-model", "secondary/other"],
        "fast": ["primary/fast-model", "secondary/other-fast"],
    }
    pricing = described["pricing"]
    assert pricing["unit"] == "USD per 1M tokens"
    assert pricing["models"]["agent-model"]["input"] == 2.0
    assert pricing["models"]["backup-model"] == {"priced": False}
    assert pricing["unpriced_models"] == ["backup-model", "other-fast"]
    assert described["resilience"]["max_retries"] == 3
    assert described["resilience"]["breaker_cooldown_s"] == 45
    assert set(described["breakers"].values()) == {"closed"}
    assert set(described["breakers"]) == {
        "primary/agent-model",
        "primary/backup-model",
        "primary/fast-model",
        "secondary/other",
        "secondary/other-fast",
    }


def test_describe_without_a_fallback_provider(clock, sleep) -> None:
    gateway = ResilientLLMGateway(ScriptedProvider(), clock=clock, sleep=sleep, mock=True)

    described = gateway.describe()

    assert described["mock"] is True
    assert described["fallback_provider"] is None
    assert described["chain"]["fast"] == ["primary/fast-model", "primary/agent-model"]
