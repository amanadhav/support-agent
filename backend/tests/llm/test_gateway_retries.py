"""Retries on one target: counts, backoff schedule, retry-after, and what never retries."""

from __future__ import annotations

import random

import pytest

from app.contracts.domain import Usage
from app.contracts.interfaces import LLMGateway
from app.contracts.llm import (
    AttemptFailed,
    LLMErrorKind,
    LLMUnavailable,
    MessageEnd,
    TextDelta,
    ToolUseComplete,
    ToolUseStart,
)
from app.llm.gateway import ResilientLLMGateway
from app.llm.policy import ResiliencePolicy
from app.llm.pricing import ModelPrice, PriceTable

from .conftest import user_request
from .fakes import (
    FakeClock,
    RecordingSleep,
    ScriptedProvider,
    UpperBoundRandom,
    crash,
    drain,
    fail,
    ok,
    silent_end,
    tool_call,
)


def gateway_for(
    provider: ScriptedProvider,
    clock: FakeClock,
    sleep: RecordingSleep,
    *,
    policy: ResiliencePolicy | None = None,
    prices: PriceTable | None = None,
    rng: random.Random | None = None,
) -> ResilientLLMGateway:
    return ResilientLLMGateway(
        provider,
        policy=policy or ResiliencePolicy(),
        prices=prices,
        clock=clock,
        sleep=sleep,
        rng=rng or UpperBoundRandom(),
    )


def failures_in(events: list) -> list[AttemptFailed]:
    return [event for event in events if isinstance(event, AttemptFailed)]


async def test_gateway_satisfies_the_contract_protocol(clock, sleep) -> None:
    assert isinstance(gateway_for(ScriptedProvider(), clock, sleep), LLMGateway)


async def test_success_relays_events_and_completes_the_record(clock, sleep) -> None:
    usage = Usage(input_tokens=1000, output_tokens=200, cache_read_tokens=4000)
    provider = ScriptedProvider(
        scripts={
            "agent-model": [
                ok(
                    chunks=["Refunds ", "take 5 days."],
                    usage=usage,
                    clock=clock,
                    first_token_ms=120,
                    total_ms=900,
                )
            ]
        }
    )
    prices = PriceTable({"agent-model": ModelPrice(2.0, 10.0, 0.1, 2.5)})
    gateway = gateway_for(provider, clock, sleep, prices=prices)

    events = await drain(gateway.stream(user_request(purpose="agent")))

    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Refunds ", "take 5 days."]
    assert [type(e) for e in events].count(MessageEnd) == 1
    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert end.stop_reason == "end_turn"
    record = end.record
    assert record.call_id.startswith("call_")
    assert (record.purpose, record.provider, record.model) == ("agent", "primary", "agent-model")
    assert (record.status, record.attempts, record.error_kind) == ("ok", 1, None)
    assert (record.ttft_ms, record.latency_ms) == (120.0, 900.0)
    assert record.usage == usage
    # 1000 * 2 + 200 * 10 + 4000 * 0.1 = 4400 USD per million tokens
    assert record.cost_usd == pytest.approx(0.0044)
    assert record.stop_reason == "end_turn"
    assert record.fallback_from is None


async def test_tool_events_are_relayed_before_the_final_message(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={"agent-model": [tool_call("verify_identity", {"email": "bob@startup.example"})]}
    )

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    assert [type(e) for e in events] == [ToolUseStart, ToolUseComplete, MessageEnd]
    assert events[-1].stop_reason == "tool_use"
    # Time to first token is taken at the first streamed event, and a tool start counts.
    assert events[-1].record.ttft_ms == 0.0


async def test_retryable_errors_retry_with_exponential_backoff(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={
            "agent-model": [
                fail(LLMErrorKind.SERVER_ERROR),
                fail(LLMErrorKind.OVERLOADED),
                ok("Recovered."),
            ]
        }
    )
    gateway = gateway_for(provider, clock, sleep)

    events = await drain(gateway.stream(user_request()))

    first, second = failures_in(events)
    assert (first.attempt, first.error_kind, first.will_retry) == (1, "server_error", True)
    assert (second.attempt, second.error_kind, second.will_retry) == (2, "overloaded", True)
    assert (first.retry_in_ms, second.retry_in_ms) == (500.0, 1000.0)
    assert first.fallback_to is None and second.fallback_to is None
    assert sleep.calls == [0.5, 1.0]
    assert provider.models_called() == ["agent-model"] * 3
    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert end.record.attempts == 3
    assert end.record.latency_ms == 1500.0  # the two backoff sleeps are part of the call
    assert end.record.fallback_from is None


async def test_backoff_doubles_until_the_cap(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=4, backoff_base_s=1.0, backoff_cap_s=3.0)
    provider = ScriptedProvider(
        scripts={"agent-model": [fail(LLMErrorKind.CONNECTION)] * 4 + [ok()]}
    )

    await drain(gateway_for(provider, clock, sleep, policy=policy).stream(user_request()))

    assert sleep.calls == [1.0, 2.0, 3.0, 3.0]


async def test_backoff_uses_full_jitter_from_the_injected_random_source(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={"agent-model": [fail(LLMErrorKind.TIMEOUT), fail(LLMErrorKind.TIMEOUT), ok()]}
    )
    gateway = gateway_for(provider, clock, sleep, rng=random.Random(7))

    await drain(gateway.stream(user_request()))

    expected = random.Random(7)
    assert sleep.calls == [expected.uniform(0.0, 0.5), expected.uniform(0.0, 1.0)]
    assert 0.0 <= sleep.calls[0] <= 0.5 and 0.0 <= sleep.calls[1] <= 1.0


async def test_retry_after_is_honoured_instead_of_the_backoff_schedule(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={"agent-model": [fail(LLMErrorKind.RATE_LIMIT, retry_after_s=2.5), ok()]}
    )

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    assert sleep.calls == [2.5]
    assert failures_in(events)[0].retry_in_ms == 2500.0


async def test_retry_after_is_capped_by_the_backoff_cap(clock, sleep) -> None:
    policy = ResiliencePolicy(backoff_cap_s=8.0)
    provider = ScriptedProvider(
        scripts={"agent-model": [fail(LLMErrorKind.RATE_LIMIT, retry_after_s=120.0), ok()]}
    )

    await drain(gateway_for(provider, clock, sleep, policy=policy).stream(user_request()))

    assert sleep.calls == [8.0]


async def test_retries_stop_at_max_retries_and_raise_when_nothing_is_left(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=2)
    models = ScriptedProvider().models
    provider = ScriptedProvider(
        scripts={
            models.agent: [fail(LLMErrorKind.SERVER_ERROR)] * 3,
            models.agent_fallback: [fail(LLMErrorKind.SERVER_ERROR)] * 3,
        }
    )
    gateway = gateway_for(provider, clock, sleep, policy=policy)

    events: list = []
    with pytest.raises(LLMUnavailable) as raised:
        async for event in gateway.stream(user_request()):
            events.append(event)

    assert provider.models_called() == ["agent-model"] * 3 + ["backup-model"] * 3
    assert raised.value.attempts == failures_in(events)
    assert len(raised.value.attempts) == 6
    assert raised.value.last_kind == "server_error"
    last_on_first, last_on_second = raised.value.attempts[2], raised.value.attempts[5]
    assert (last_on_first.will_retry, last_on_first.fallback_to) == (False, "primary/backup-model")
    assert (last_on_second.will_retry, last_on_second.fallback_to) == (False, None)
    assert not any(isinstance(event, MessageEnd) for event in events)


@pytest.mark.parametrize("kind", [LLMErrorKind.AUTH, LLMErrorKind.BAD_REQUEST])
async def test_auth_and_bad_request_skip_straight_to_the_next_target(clock, sleep, kind) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [fail(kind)]})

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    (failure,) = failures_in(events)
    assert (failure.will_retry, failure.retry_in_ms) == (False, None)
    assert failure.fallback_to == "primary/backup-model"
    assert sleep.calls == []
    assert provider.models_called() == ["agent-model", "backup-model"]
    assert events[-1].record.fallback_from == "primary/agent-model"


async def test_truncated_output_retries_once_without_waiting_then_falls_back(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={"agent-model": [fail(LLMErrorKind.TRUNCATED), fail(LLMErrorKind.TRUNCATED)]}
    )

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    first, second = failures_in(events)
    assert (first.will_retry, first.retry_in_ms) == (True, 0.0)
    assert (second.will_retry, second.fallback_to) == (False, "primary/backup-model")
    assert sleep.calls == []
    assert provider.models_called() == ["agent-model", "agent-model", "backup-model"]


async def test_failure_after_text_was_streamed_sets_emitted_text(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={
            "agent-model": [
                fail(LLMErrorKind.CONNECTION, after_text="Your refund will"),
                ok("Your refund will arrive in 5 days."),
            ]
        }
    )

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    assert [type(e) for e in events] == [TextDelta, AttemptFailed, TextDelta, MessageEnd]
    failure = events[1]
    assert failure.emitted_text is True and failure.will_retry is True
    assert events[-1].content[0].text == "Your refund will arrive in 5 days."


async def test_failure_before_any_text_leaves_emitted_text_false(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [fail(LLMErrorKind.SERVER_ERROR), ok()]})

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    assert failures_in(events)[0].emitted_text is False


async def test_stream_that_ends_without_a_final_message_is_a_connection_failure(
    clock, sleep
) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [silent_end(), ok("Complete answer.")]})

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    (failure,) = failures_in(events)
    assert (failure.error_kind, failure.emitted_text, failure.will_retry) == (
        "connection",
        True,
        True,
    )
    assert events[-1].content[0].text == "Complete answer."


async def test_unexpected_adapter_exception_moves_on_without_retrying(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [crash(RuntimeError("boom"))]})

    events = await drain(gateway_for(provider, clock, sleep).stream(user_request()))

    (failure,) = failures_in(events)
    assert failure.error_kind == "server_error"
    assert "RuntimeError: boom" in failure.message
    assert (failure.will_retry, failure.fallback_to) == (False, "primary/backup-model")
    assert provider.models_called() == ["agent-model", "backup-model"]
    assert isinstance(events[-1], MessageEnd)
