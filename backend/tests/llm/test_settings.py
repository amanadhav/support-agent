from __future__ import annotations

import random

import pytest
from pydantic import ValidationError

from app.llm.policy import ResiliencePolicy
from app.llm.settings import LLMSettings


def test_defaults_choose_current_models_per_provider_and_role(settings_factory) -> None:
    settings = settings_factory()

    assert settings.provider == "auto"
    assert settings.fallback_provider is None
    assert settings.anthropic_agent_model == "claude-sonnet-5-5"
    assert settings.anthropic_fast_model == "claude-haiku-5-5"
    assert settings.anthropic_fallback_agent_model == "claude-haiku-5-5"
    assert settings.openai_agent_model == "gpt-5.6-terra"
    assert settings.openai_fast_model == "gpt-6-luna"
    assert settings.openai_fallback_agent_model == "gpt-6-luna"


def test_auto_prefers_anthropic_then_openai_then_mock(settings_factory) -> None:
    assert settings_factory().resolved_provider() == "mock"
    assert settings_factory(openai_api_key="sk-o").resolved_provider() == "openai"
    assert (
        settings_factory(anthropic_api_key="sk-a", openai_api_key="sk-o").resolved_provider()
        == "anthropic"
    )


def test_an_explicit_provider_wins_over_the_keys_present(settings_factory) -> None:
    settings = settings_factory(provider="mock", anthropic_api_key="sk-a")

    assert settings.resolved_provider() == "mock"


def test_values_come_from_prefixed_and_vendor_environment_variables(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.groq.com/openai/v1")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "anthropic")
    monkeypatch.setenv("LLM_OPENAI_AGENT_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("LLM_FIRST_TOKEN_TIMEOUT_S", "4.5")
    monkeypatch.setenv("LLM_MAX_RETRIES", "1")
    monkeypatch.setenv("LLM_BREAKER_COOLDOWN_S", "12")
    monkeypatch.setenv("LLM_MOCK_DELAY_MS", "0")

    settings = LLMSettings(_env_file=None)

    assert settings.anthropic_api_key.get_secret_value() == "sk-ant-test"
    assert settings.openai_api_key.get_secret_value() == "sk-openai-test"
    assert settings.openai_base_url == "https://api.groq.com/openai/v1"
    assert (settings.provider, settings.fallback_provider) == ("openai", "anthropic")
    assert settings.openai_agent_model == "llama-3.3-70b-versatile"
    assert (settings.first_token_timeout_s, settings.max_retries) == (4.5, 1)
    assert (settings.breaker_cooldown_s, settings.mock_delay_ms) == (12.0, 0)


def test_keys_are_not_leaked_by_repr(settings_factory) -> None:
    settings = settings_factory(anthropic_api_key="sk-ant-very-secret")

    assert "very-secret" not in repr(settings)


def test_blank_values_behave_like_unset_variables(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("OPENAI_API_KEY", "   ")
    monkeypatch.setenv("OPENAI_BASE_URL", "")
    monkeypatch.setenv("LLM_FALLBACK_PROVIDER", "")
    monkeypatch.setenv("LLM_ANTHROPIC_AGENT_EFFORT", "")
    monkeypatch.setenv("LLM_OPENAI_REASONING_EFFORT", "")

    settings = LLMSettings(_env_file=None)

    assert settings.anthropic_api_key is None and settings.openai_api_key is None
    assert settings.openai_base_url is None and settings.fallback_provider is None
    assert settings.anthropic_agent_effort is None
    assert settings.openai_reasoning_effort is None
    assert settings.resolved_provider() == "mock"


def test_openai_dialect_follows_the_base_url_unless_set(settings_factory) -> None:
    assert settings_factory().resolved_openai_dialect() == "openai"
    assert (
        settings_factory(openai_base_url="http://localhost:11434/v1").resolved_openai_dialect()
        == "compat"
    )
    assert (
        settings_factory(
            openai_base_url="https://openrouter.ai/api/v1", openai_dialect="openai"
        ).resolved_openai_dialect()
        == "openai"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"provider": "bedrock"},
        {"fallback_provider": "auto"},
        {"max_retries": -1},
        {"first_token_timeout_s": 0},
        {"breaker_failure_threshold": 0},
        {"mock_delay_ms": -5},
    ],
)
def test_invalid_values_are_rejected(settings_factory, bad) -> None:
    with pytest.raises(ValidationError):
        settings_factory(**bad)


def test_policy_carries_the_resilience_values(settings_factory) -> None:
    settings = settings_factory(
        first_token_timeout_s=3,
        stream_idle_timeout_s=4,
        total_timeout_s=30,
        max_retries=1,
        backoff_base_s=0.2,
        backoff_cap_s=2,
        breaker_failure_threshold=7,
        breaker_cooldown_s=11,
        chaos_timeout_delay_ms=250,
    )

    assert settings.policy() == ResiliencePolicy(
        first_token_timeout_s=3,
        stream_idle_timeout_s=4,
        total_timeout_s=30,
        max_retries=1,
        backoff_base_s=0.2,
        backoff_cap_s=2,
        breaker_failure_threshold=7,
        breaker_cooldown_s=11,
        chaos_timeout_delay_s=0.25,
    )


def test_backoff_stays_between_zero_and_the_exponential_ceiling() -> None:
    policy = ResiliencePolicy(backoff_base_s=0.5, backoff_cap_s=4.0)
    rng = random.Random(42)

    for retry_number, ceiling in [(1, 0.5), (2, 1.0), (3, 2.0), (4, 4.0), (5, 4.0), (9, 4.0)]:
        delays = [policy.backoff_s(retry_number, retry_after_s=None, rng=rng) for _ in range(200)]
        assert all(0.0 <= delay <= ceiling for delay in delays)
        assert max(delays) > ceiling * 0.8  # the whole range is used, not a fixed delay


def test_backoff_prefers_a_capped_retry_after_and_never_goes_negative() -> None:
    policy = ResiliencePolicy(backoff_base_s=0.5, backoff_cap_s=4.0)
    rng = random.Random(1)

    assert policy.backoff_s(1, retry_after_s=1.5, rng=rng) == 1.5
    assert policy.backoff_s(1, retry_after_s=60.0, rng=rng) == 4.0
    assert policy.backoff_s(1, retry_after_s=-3.0, rng=rng) == 0.0
