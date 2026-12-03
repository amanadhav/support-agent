"""Agent settings: every variable under the AGENT_ prefix."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from app.core.settings_base import ModuleSettings


class AgentSettings(ModuleSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_")

    # Model calls allowed in the REASON loop of one turn, tool round trips included.
    max_model_calls: int = Field(default=6, ge=1, le=20)
    # Window of model-facing history sent with each call and kept on the session.
    history_max_messages: int = Field(default=30, ge=2)
    history_max_chars: int = Field(default=24_000, ge=1_000)
    agent_max_tokens: int = Field(default=1024, ge=64)
    # The intent call runs before anything the customer sees. Past this budget the turn
    # goes on with the keyword classifier instead of waiting on a slow fast-model call.
    intent_timeout_s: float = Field(default=3.0, gt=0)
    # Characters of passage text kept in retrieval events. The trace keeps full text.
    passage_preview_chars: int = Field(default=240, ge=40)
    # Post-answer grounding check. Off skips the extra fast-model call per answer.
    verify_answers: bool = True
