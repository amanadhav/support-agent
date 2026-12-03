"""LLM module settings: provider chain, models per role, timeouts, retries, breaker.

Every value can be overridden through the environment with the `LLM_` prefix, for example
`LLM_PROVIDER=mock` or `LLM_ANTHROPIC_AGENT_MODEL=claude-opus-5-5`. Vendor credentials use
their standard unprefixed names (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL`).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import SettingsConfigDict

from app.core.settings_base import ModuleSettings

from .policy import ResiliencePolicy

ProviderChoice = Literal["auto", "anthropic", "openai", "mock"]
ProviderName = Literal["anthropic", "openai", "mock"]
OpenAIDialect = Literal["auto", "openai", "compat"]


class LLMSettings(ModuleSettings):
    model_config = SettingsConfigDict(env_prefix="LLM_")

    # ----------------------------------------------------------------- provider chain
    # auto: anthropic when ANTHROPIC_API_KEY is set, else openai when OPENAI_API_KEY is set,
    # else the offline mock model.
    provider: ProviderChoice = "auto"
    fallback_provider: ProviderName | None = None

    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    # Any OpenAI-compatible endpoint: Groq, the Gemini compatibility endpoint, OpenRouter, Ollama.
    openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")

    # ----------------------------------------------------------------- Anthropic models
    # The agent role balances quality and latency because the same model answers live voice.
    # The fast role serves the intent classifier and the grounding judge.
    anthropic_agent_model: str = "claude-sonnet-5-5"
    anthropic_fast_model: str = "claude-haiku-5-5"
    anthropic_fallback_agent_model: str | None = "claude-haiku-5-5"
    # output_config.effort per role. Low keeps time to first token short: from medium up the
    # agent model thinks before almost every reply. Empty omits the parameter (older models).
    anthropic_agent_effort: str | None = "low"
    anthropic_fast_effort: str | None = "low"

    # ----------------------------------------------------------------- OpenAI-compatible models
    # Chat Completions with tools needs models that accept reasoning_effort "none".
    openai_agent_model: str = "gpt-5.6-terra"
    openai_fast_model: str = "gpt-6-luna"
    openai_fallback_agent_model: str | None = "gpt-6-luna"
    # openai: max_completion_tokens plus reasoning_effort, no sampling temperature.
    # compat: classic Chat Completions (max_tokens, temperature) as served by other vendors.
    # auto: openai when OPENAI_BASE_URL is unset, compat when it points somewhere else.
    openai_dialect: OpenAIDialect = "auto"
    # Sent in the openai dialect only. Empty omits the parameter.
    openai_reasoning_effort: str | None = "none"

    # Reasoning tokens count against the provider's output cap. This many tokens are added to
    # the request's max_tokens whenever reasoning is on, so thinking cannot starve the answer.
    reasoning_headroom_tokens: int = Field(default=1024, ge=0)

    # ----------------------------------------------------------------- resilience
    first_token_timeout_s: float = Field(default=20.0, gt=0)
    stream_idle_timeout_s: float = Field(default=20.0, gt=0)
    total_timeout_s: float = Field(default=90.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=10)
    backoff_base_s: float = Field(default=0.5, ge=0)
    backoff_cap_s: float = Field(default=8.0, ge=0)
    breaker_failure_threshold: int = Field(default=5, ge=1)
    breaker_cooldown_s: float = Field(default=30.0, ge=0)

    # ----------------------------------------------------------------- mock, chaos, pricing
    mock_delay_ms: int = Field(default=15, ge=0)  # pause between streamed chunks
    # How long a chaos-simulated timeout takes. The real timeout is never waited for.
    chaos_timeout_delay_ms: int = Field(default=400, ge=0)
    # JSON object of per-model price overrides, see app.llm.pricing.
    pricing_json: str | None = None

    @field_validator(
        "fallback_provider",
        "anthropic_api_key",
        "openai_api_key",
        "openai_base_url",
        "anthropic_fallback_agent_model",
        "anthropic_agent_effort",
        "anthropic_fast_effort",
        "openai_fallback_agent_model",
        "openai_reasoning_effort",
        "pricing_json",
        mode="before",
    )
    @classmethod
    def _blank_means_unset(cls, value: object) -> object:
        """`KEY=` lines copied from .env.example must behave like a missing variable."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # ----------------------------------------------------------------- derived values

    def resolved_provider(self) -> ProviderName:
        if self.provider != "auto":
            return self.provider
        if self.anthropic_api_key is not None:
            return "anthropic"
        if self.openai_api_key is not None:
            return "openai"
        return "mock"

    def resolved_openai_dialect(self) -> Literal["openai", "compat"]:
        if self.openai_dialect != "auto":
            return self.openai_dialect
        return "compat" if self.openai_base_url else "openai"

    def policy(self) -> ResiliencePolicy:
        return ResiliencePolicy(
            first_token_timeout_s=self.first_token_timeout_s,
            stream_idle_timeout_s=self.stream_idle_timeout_s,
            total_timeout_s=self.total_timeout_s,
            max_retries=self.max_retries,
            backoff_base_s=self.backoff_base_s,
            backoff_cap_s=self.backoff_cap_s,
            breaker_failure_threshold=self.breaker_failure_threshold,
            breaker_cooldown_s=self.breaker_cooldown_s,
            chaos_timeout_delay_s=self.chaos_timeout_delay_ms / 1000.0,
        )
