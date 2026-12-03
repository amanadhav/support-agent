"""Build the gateway from settings, failing at startup when configuration is incomplete."""

from __future__ import annotations

from app.contracts.interfaces import LLMGateway, LLMProvider

from .gateway import ResilientLLMGateway
from .mock import MockProvider
from .mock.provider import FREE_MODELS, MOCK_MODELS, STANDBY_MODELS, STANDBY_NAME
from .pricing import PriceTable
from .providers.anthropic_provider import AnthropicProvider
from .providers.base import ModelMap
from .providers.openai_compat import OpenAICompatProvider
from .settings import LLMSettings, ProviderName


class LLMConfigurationError(RuntimeError):
    """The LLM settings cannot produce a working provider."""


def build_gateway(settings: LLMSettings | None = None) -> LLMGateway:
    """Build the resilient gateway described by `settings` (default: the environment)."""
    cfg = settings or LLMSettings()
    primary_name = cfg.resolved_provider()
    primary = _build_provider(primary_name, cfg)

    fallback: LLMProvider | None = None
    if cfg.fallback_provider is not None:
        fallback = _build_provider(
            cfg.fallback_provider, cfg, standby=cfg.fallback_provider == primary_name
        )
    elif primary_name == "mock":
        # Chaos needs somewhere to fall back to, even with no real provider configured.
        fallback = _mock(cfg, standby=True)

    return ResilientLLMGateway(
        primary,
        fallback=fallback,
        policy=cfg.policy(),
        prices=PriceTable.from_json(cfg.pricing_json, free_models=FREE_MODELS),
        mock=primary_name == "mock",
    )


def _build_provider(name: ProviderName, cfg: LLMSettings, *, standby: bool = False) -> LLMProvider:
    if name == "mock":
        return _mock(cfg, standby=standby)
    if name == "anthropic":
        if cfg.anthropic_api_key is None:
            raise LLMConfigurationError(
                "the anthropic provider needs ANTHROPIC_API_KEY, or set LLM_PROVIDER=mock"
            )
        return AnthropicProvider(
            models=ModelMap(
                agent=cfg.anthropic_agent_model,
                fast=cfg.anthropic_fast_model,
                agent_fallback=cfg.anthropic_fallback_agent_model,
            ),
            api_key=cfg.anthropic_api_key.get_secret_value(),
            agent_effort=cfg.anthropic_agent_effort,
            fast_effort=cfg.anthropic_fast_effort,
            reasoning_headroom_tokens=cfg.reasoning_headroom_tokens,
            request_timeout_s=cfg.total_timeout_s,
        )
    if cfg.openai_api_key is None:
        raise LLMConfigurationError(
            "the openai provider needs OPENAI_API_KEY (any value for keyless local endpoints "
            "such as Ollama), or set LLM_PROVIDER=mock"
        )
    return OpenAICompatProvider(
        models=ModelMap(
            agent=cfg.openai_agent_model,
            fast=cfg.openai_fast_model,
            agent_fallback=cfg.openai_fallback_agent_model,
        ),
        api_key=cfg.openai_api_key.get_secret_value(),
        base_url=cfg.openai_base_url,
        dialect=cfg.resolved_openai_dialect(),
        reasoning_effort=cfg.openai_reasoning_effort,
        reasoning_headroom_tokens=cfg.reasoning_headroom_tokens,
        request_timeout_s=cfg.total_timeout_s,
    )


def _mock(cfg: LLMSettings, *, standby: bool) -> MockProvider:
    if standby:
        return MockProvider(name=STANDBY_NAME, models=STANDBY_MODELS, delay_ms=cfg.mock_delay_ms)
    return MockProvider(models=MOCK_MODELS, delay_ms=cfg.mock_delay_ms)
