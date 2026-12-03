from __future__ import annotations

from app.contracts.domain import LLMCallRecord, SessionTotals, ToolCallRecord, TurnTotals, Usage
from app.observability import apply_turn_totals, compute_turn_totals


def call(cost: float, **usage: int) -> LLMCallRecord:
    return LLMCallRecord(
        call_id="call_1",
        purpose="agent",
        provider="anthropic",
        model="claude-sonnet-5-5",
        status="ok",
        usage=Usage(**usage),
        cost_usd=cost,
    )


def test_turn_totals_sum_usage_and_cost_and_count_calls() -> None:
    llm_calls = [
        call(0.1, input_tokens=10, output_tokens=1, cache_read_tokens=5),
        call(0.2, input_tokens=20, output_tokens=2, cache_write_tokens=7),
    ]
    tool_calls = [ToolCallRecord(call_id="call_t1", name="lookup", status="denied")]

    totals = compute_turn_totals(llm_calls, tool_calls, latency_ms=1234.56789, ttft_ms=200.00049)

    assert totals == TurnTotals(
        latency_ms=1234.568,
        ttft_ms=200.0,
        input_tokens=30,
        output_tokens=3,
        cache_read_tokens=5,
        cache_write_tokens=7,
        cost_usd=0.3,  # 0.1 + 0.2 is 0.30000000000000004 without rounding
        llm_calls=2,
        tool_calls=1,
    )


def test_failed_llm_calls_still_count_as_calls() -> None:
    failed = call(0.0).model_copy(update={"status": "error", "error_kind": "timeout"})

    assert compute_turn_totals([failed], [], latency_ms=5).llm_calls == 1


def test_session_totals_accumulate_turn_after_turn() -> None:
    first = TurnTotals(
        latency_ms=2260,
        ttft_ms=820,
        input_tokens=4042,
        output_tokens=153,
        cache_read_tokens=5400,
        cache_write_tokens=10,
        cost_usd=0.0071,
        llm_calls=3,
        tool_calls=0,
    )
    second = TurnTotals(latency_ms=3650.5, cost_usd=0.0214, llm_calls=4, tool_calls=5)

    totals = apply_turn_totals(apply_turn_totals(SessionTotals(), first), second)

    assert totals == SessionTotals(
        turns=2,
        llm_calls=7,
        tool_calls=5,
        input_tokens=4042,
        output_tokens=153,
        cache_read_tokens=5400,
        cache_write_tokens=10,
        cost_usd=0.0285,
        total_latency_ms=5910.5,
    )


def test_applying_totals_does_not_change_its_inputs() -> None:
    session, turn = SessionTotals(turns=1, cost_usd=0.5), TurnTotals(cost_usd=0.25, llm_calls=1)

    result = apply_turn_totals(session, turn)

    assert result is not session
    assert session == SessionTotals(turns=1, cost_usd=0.5)
    assert turn == TurnTotals(cost_usd=0.25, llm_calls=1)
