"""Token, cost, and latency roll-ups: records to a turn, turns to a session."""

from __future__ import annotations

from collections.abc import Sequence

from app.contracts.domain import LLMCallRecord, SessionTotals, ToolCallRecord, TurnTotals

_COST_DECIMALS = 6  # micro-dollars: enough for single calls, and hides float summation noise
_MS_DECIMALS = 3


def compute_turn_totals(
    llm_calls: Sequence[LLMCallRecord],
    tool_calls: Sequence[ToolCallRecord],
    *,
    latency_ms: float,
    ttft_ms: float | None = None,
) -> TurnTotals:
    """Totals of one turn, derived from its records so the two can never disagree."""
    return TurnTotals(
        latency_ms=round(latency_ms, _MS_DECIMALS),
        ttft_ms=None if ttft_ms is None else round(ttft_ms, _MS_DECIMALS),
        input_tokens=sum(call.usage.input_tokens for call in llm_calls),
        output_tokens=sum(call.usage.output_tokens for call in llm_calls),
        cache_read_tokens=sum(call.usage.cache_read_tokens for call in llm_calls),
        cache_write_tokens=sum(call.usage.cache_write_tokens for call in llm_calls),
        cost_usd=round(sum(call.cost_usd for call in llm_calls), _COST_DECIMALS),
        llm_calls=len(llm_calls),
        tool_calls=len(tool_calls),
    )


def apply_turn_totals(session_totals: SessionTotals, turn_totals: TurnTotals) -> SessionTotals:
    """Return the session totals with one more turn added. The inputs are not changed."""
    return SessionTotals(
        turns=session_totals.turns + 1,
        llm_calls=session_totals.llm_calls + turn_totals.llm_calls,
        tool_calls=session_totals.tool_calls + turn_totals.tool_calls,
        input_tokens=session_totals.input_tokens + turn_totals.input_tokens,
        output_tokens=session_totals.output_tokens + turn_totals.output_tokens,
        cache_read_tokens=session_totals.cache_read_tokens + turn_totals.cache_read_tokens,
        cache_write_tokens=session_totals.cache_write_tokens + turn_totals.cache_write_tokens,
        cost_usd=round(session_totals.cost_usd + turn_totals.cost_usd, _COST_DECIMALS),
        total_latency_ms=round(
            session_totals.total_latency_ms + turn_totals.latency_ms, _MS_DECIMALS
        ),
    )
