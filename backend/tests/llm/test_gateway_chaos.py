"""Chaos flags: each one must exercise the same paths a real outage would."""

from __future__ import annotations

import pytest

from app.contracts.domain import ChaosFlags
from app.contracts.llm import AttemptFailed, LLMUnavailable, MessageEnd
from app.llm.gateway import ResilientLLMGateway
from app.llm.policy import ResiliencePolicy
from app.llm.providers.base import ModelMap

from .conftest import user_request
from .fakes import FakeClock, RecordingSleep, ScriptedProvider, UpperBoundRandom, drain

POLICY = ResiliencePolicy(max_retries=2, chaos_timeout_delay_s=0.4, breaker_failure_threshold=2)


def gateway_for(
    primary: ScriptedProvider,
    clock: FakeClock,
    sleep: RecordingSleep,
    fallback: ScriptedProvider | None = None,
) -> ResilientLLMGateway:
    return ResilientLLMGateway(
        primary, fallback=fallback, policy=POLICY, clock=clock, sleep=sleep, rng=UpperBoundRandom()
    )


def failures_in(events: list) -> list[AttemptFailed]:
    return [event for event in events if isinstance(event, AttemptFailed)]


async def test_server_error_fails_the_first_attempt_and_the_retry_succeeds(clock, sleep) -> None:
    primary = ScriptedProvider()
    gateway = gateway_for(primary, clock, sleep)

    events = await drain(gateway.stream(user_request(), chaos=ChaosFlags(llm_server_error=True)))

    (failure,) = failures_in(events)
    assert (failure.error_kind, failure.attempt, failure.will_retry) == ("server_error", 1, True)
    assert sleep.calls == [0.5]
    assert primary.models_called() == ["agent-model"]  # the injected attempt never left
    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert (end.record.model, end.record.attempts, end.record.fallback_from) == (
        "agent-model",
        2,
        None,
    )


async def test_rate_limit_fails_every_attempt_on_the_first_target_then_falls_back(
    clock, sleep
) -> None:
    primary = ScriptedProvider()
    gateway = gateway_for(primary, clock, sleep)

    events = await drain(gateway.stream(user_request(), chaos=ChaosFlags(llm_rate_limit=True)))

    failures = failures_in(events)
    assert [f.error_kind for f in failures] == ["rate_limit"] * 3
    assert [f.will_retry for f in failures] == [True, True, False]
    assert failures[-1].fallback_to == "primary/backup-model"
    assert primary.models_called() == ["backup-model"]
    assert events[-1].record.fallback_from == "primary/agent-model"
    assert events[-1].record.attempts == 4


async def test_timeout_is_simulated_with_a_short_delay_and_falls_back(clock, sleep) -> None:
    primary = ScriptedProvider()
    gateway = gateway_for(primary, clock, sleep)

    events = await drain(gateway.stream(user_request(), chaos=ChaosFlags(llm_timeout=True)))

    failures = failures_in(events)
    assert [f.error_kind for f in failures] == ["timeout"] * 3
    # Simulated delay before each attempt, backoff between attempts. Never the real timeout.
    assert sleep.calls == [0.4, 0.5, 0.4, 1.0, 0.4]
    assert primary.models_called() == ["backup-model"]
    assert events[-1].record.latency_ms == pytest.approx(2700.0)


async def test_fast_role_falls_back_to_the_fallback_provider_under_chaos(clock, sleep) -> None:
    primary = ScriptedProvider()
    secondary = ScriptedProvider("secondary", models=ModelMap(agent="other", fast="other-fast"))
    gateway = gateway_for(primary, clock, sleep, fallback=secondary)

    events = await drain(
        gateway.stream(user_request(role="fast"), chaos=ChaosFlags(llm_rate_limit=True))
    )

    assert primary.calls == []
    assert secondary.models_called() == ["other-fast"]
    assert events[-1].record.fallback_from == "primary/fast-model"


async def test_fast_role_without_a_fallback_provider_falls_back_to_the_agent_model(
    clock, sleep
) -> None:
    primary = ScriptedProvider()
    gateway = gateway_for(primary, clock, sleep)

    events = await drain(
        gateway.stream(
            user_request(role="fast", purpose="verify"), chaos=ChaosFlags(llm_rate_limit=True)
        )
    )

    assert primary.models_called() == ["agent-model"]
    assert failures_in(events)[-1].fallback_to == "primary/agent-model"
    assert events[-1].record.fallback_from == "primary/fast-model"
    assert events[-1].record.purpose == "verify"


async def test_all_down_fails_every_target_and_raises_unavailable(clock, sleep) -> None:
    primary = ScriptedProvider()
    secondary = ScriptedProvider("secondary", models=ModelMap(agent="other", fast="other-fast"))
    gateway = gateway_for(primary, clock, sleep, fallback=secondary)

    with pytest.raises(LLMUnavailable) as raised:
        await drain(gateway.stream(user_request(), chaos=ChaosFlags(llm_all_down=True)))

    attempts = raised.value.attempts
    assert [a.model for a in attempts] == ["agent-model"] * 3 + ["backup-model"] * 3 + ["other"] * 3
    assert raised.value.last_kind == "connection"
    assert primary.calls == [] and secondary.calls == []


async def test_all_down_wins_over_the_other_flags(clock, sleep) -> None:
    gateway = gateway_for(ScriptedProvider(), clock, sleep)
    chaos = ChaosFlags(llm_all_down=True, llm_server_error=True, llm_rate_limit=True)

    with pytest.raises(LLMUnavailable):
        await drain(gateway.stream(user_request(), chaos=chaos))


async def test_injected_faults_never_open_the_shared_breaker(clock, sleep) -> None:
    primary = ScriptedProvider()
    gateway = gateway_for(primary, clock, sleep)

    for _ in range(3):
        await drain(gateway.stream(user_request(), chaos=ChaosFlags(llm_rate_limit=True)))

    # Nine injected failures against a threshold of two: other sessions are unaffected.
    assert gateway.describe()["breakers"]["primary/agent-model"] == "closed"
    events = await drain(gateway.stream(user_request()))
    assert events[-1].record.model == "agent-model"


async def test_inactive_flags_change_nothing(clock, sleep) -> None:
    primary = ScriptedProvider()
    gateway = gateway_for(primary, clock, sleep)

    events = await drain(gateway.stream(user_request(), chaos=ChaosFlags(tool_failure="always")))

    assert failures_in(events) == []
    assert sleep.calls == []
