"""Helpers shared by the provider adapters."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

from app.contracts.domain import LLMCallRecord, Usage
from app.contracts.llm import LLMRequest, StopReason
from app.core.clock import utc_now

# Role name the gateway uses to ask a provider for its same-provider fallback agent model.
AGENT_FALLBACK_ROLE = "agent_fallback"


@dataclass(frozen=True)
class ModelMap:
    """Which model a provider uses for each role."""

    agent: str
    fast: str
    agent_fallback: str | None = None

    def for_role(self, role: str) -> str:
        if role == "agent":
            return self.agent
        if role == "fast":
            return self.fast
        if role == AGENT_FALLBACK_ROLE:
            return self.agent_fallback or self.agent
        raise ValueError(f"unknown model role: {role!r}")


def parse_tool_input(raw: str) -> dict[str, Any] | None:
    """Strictly parse the streamed JSON arguments of one tool call.

    Returns None when the JSON is cut off or is not an object. Tolerant parsers turn a
    truncated input into a plausible partial object, which must never reach a tool.
    """
    try:
        value = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def resolve_stop_reason(raw: StopReason, *, has_tool_calls: bool) -> StopReason:
    """Normalise the stop reason so callers can act on it without provider knowledge.

    Complete tool calls always mean `tool_use`: some endpoints report `stop` with tool
    calls, and a token limit hit right after a finished call still leaves calls to run.
    """
    if raw == "refusal":
        return "refusal"
    return "tool_use" if has_tool_calls else raw


def draft_record(
    *, provider: str, model: str, request: LLMRequest, usage: Usage, stop_reason: str
) -> LLMCallRecord:
    """What an adapter knows about a finished call. The gateway fills in the rest."""
    return LLMCallRecord(
        call_id="",
        purpose=request.purpose,
        provider=provider,
        model=model,
        status="ok",
        usage=usage,
        stop_reason=stop_reason,
    )


def retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """Seconds the server asked us to wait, from `retry-after-ms` or `retry-after`."""
    millis = headers.get("retry-after-ms")
    if millis is not None:
        try:
            return max(float(millis) / 1000.0, 0.0)
        except ValueError:
            pass
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max((when - utc_now()).total_seconds(), 0.0)
