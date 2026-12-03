"""build_gateway: provider selection, build-time configuration errors, mock chain."""

from __future__ import annotations

import pytest

from app.contracts.domain import ChaosFlags
from app.contracts.llm import AttemptFailed, MessageEnd
from app.llm.factory import LLMConfigurationError, build_gateway

from .conftest import user_request
from .fakes import drain


def test_no_keys_builds_the_mock_gateway_with_a_standby_target(settings_factory) -> None:
    described = build_gateway(settings_factory()).describe()

    assert described["mock"] is True
    assert described["provider"] == "mock"
    assert described["fallback_provider"] == "mock-standby"
    assert described["pricing"]["unpriced_models"] == []


def test_auto_prefers_anthropic_then_openai(settings_factory) -> None:
    both = build_gateway(settings_factory(ANTHROPIC_API_KEY="a", OPENAI_API_KEY="o")).describe()
    only_openai = build_gateway(settings_factory(OPENAI_API_KEY="o")).describe()

    assert (both["provider"], both["mock"]) == ("anthropic", False)
    assert only_openai["provider"] == "openai"
    assert only_openai["models"]["agent"] == "gpt-5.6-terra"


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
def test_missing_key_fails_at_build_time(settings_factory, provider: str) -> None:
    with pytest.raises(LLMConfigurationError, match="API_KEY"):
        build_gateway(settings_factory(provider=provider))


def test_missing_key_of_the_fallback_provider_fails_at_build_time(settings_factory) -> None:
    with pytest.raises(LLMConfigurationError, match="OPENAI_API_KEY"):
        build_gateway(settings_factory(provider="mock", fallback_provider="openai"))


def test_explicit_fallback_provider_replaces_the_mock_standby(settings_factory) -> None:
    described = build_gateway(
        settings_factory(provider="anthropic", ANTHROPIC_API_KEY="a", fallback_provider="mock")
    ).describe()

    assert described["fallback_provider"] == "mock"
    assert described["chain"]["agent"][-1].startswith("mock/")


def test_model_names_and_pricing_come_from_settings(settings_factory) -> None:
    gateway = build_gateway(
        settings_factory(
            ANTHROPIC_API_KEY="a",
            anthropic_agent_model="custom-agent",
            pricing_json='{"custom-agent": {"input": 1, "output": 2}}',
        )
    )

    described = gateway.describe()

    assert described["models"]["agent"] == "custom-agent"
    assert described["pricing"]["models"]["custom-agent"]["output"] == 2.0


async def test_mock_chain_shows_retry_and_fallback_hops_under_chaos(settings_factory) -> None:
    gateway = build_gateway(settings_factory(mock_delay_ms=0, chaos_timeout_delay_ms=0))

    events = await drain(
        gateway.stream(user_request("hello"), chaos=ChaosFlags(llm_rate_limit=True))
    )

    failures = [e for e in events if isinstance(e, AttemptFailed)]
    assert failures
    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert end.record.provider == "mock-standby"
    assert end.record.fallback_from == "mock/mock-agent"
    assert end.record.cost_usd == 0.0
