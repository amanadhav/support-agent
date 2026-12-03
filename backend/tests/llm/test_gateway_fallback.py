"""Fallback order across models and providers, refusals, and the circuit breaker."""

from __future__ import annotations

import pytest

from app.contracts.llm import AttemptFailed, LLMErrorKind, LLMUnavailable, MessageEnd, TextDelta
from app.llm.gateway import ResilientLLMGateway
from app.llm.policy import ResiliencePolicy
from app.llm.providers.base import ModelMap

from .conftest import user_request
from .fakes import (
    FakeClock,
    RecordingSleep,
    ScriptedProvider,
    UpperBoundRandom,
    drain,
    fail,
    ok,
    refuse,
)

NO_RETRIES = ResiliencePolicy(max_retries=0)


def secondary_provider(**scripts) -> ScriptedProvider:
    return ScriptedProvider(
        "secondary",
        models=ModelMap(agent="other-agent", fast="other-fast", agent_fallback="other-backup"),
        scripts=scripts or None,
    )


def gateway_for(
    primary: ScriptedProvider,
    clock: FakeClock,
    sleep: RecordingSleep,
    *,
    fallback: ScriptedProvider | None = None,
    policy: ResiliencePolicy = NO_RETRIES,
) -> ResilientLLMGateway:
    return ResilientLLMGateway(
        primary, fallback=fallback, policy=policy, clock=clock, sleep=sleep, rng=UpperBoundRandom()
    )


def failures_in(events: list) -> list[AttemptFailed]:
    return [event for event in events if isinstance(event, AttemptFailed)]


# --------------------------------------------------------------------------- chain order


async def test_agent_chain_is_model_then_fallback_model_then_fallback_provider(
    clock, sleep
) -> None:
    primary = ScriptedProvider(
        scripts={
            "agent-model": [fail(LLMErrorKind.OVERLOADED)] * 3,
            "backup-model": [fail(LLMErrorKind.RATE_LIMIT)] * 3,
        }
    )
    secondary = secondary_provider()
    gateway = gateway_for(
        primary, clock, sleep, fallback=secondary, policy=ResiliencePolicy(max_retries=2)
    )

    events = await drain(gateway.stream(user_request()))

    assert primary.models_called() == ["agent-model"] * 3 + ["backup-model"] * 3
    assert secondary.models_called() == ["other-agent"]
    hops = [f.fallback_to for f in failures_in(events) if not f.will_retry]
    assert hops == ["primary/backup-model", "secondary/other-agent"]
    end = events[-1]
    assert isinstance(end, MessageEnd)
    assert (end.record.provider, end.record.model) == ("secondary", "other-agent")
    assert end.record.fallback_from == "primary/agent-model"
    assert end.record.attempts == 7


async def test_fast_role_skips_the_fallback_agent_model(clock, sleep) -> None:
    primary = ScriptedProvider(scripts={"fast-model": [fail(LLMErrorKind.SERVER_ERROR)]})
    secondary = secondary_provider()
    gateway = gateway_for(primary, clock, sleep, fallback=secondary)

    events = await drain(gateway.stream(user_request(role="fast", purpose="intent")))

    assert primary.models_called() == ["fast-model"]
    assert secondary.models_called() == ["other-fast"]
    assert failures_in(events)[0].fallback_to == "secondary/other-fast"
    assert events[-1].record.purpose == "intent"


async def test_identical_fallback_model_is_not_tried_twice(clock, sleep) -> None:
    primary = ScriptedProvider(
        models=ModelMap(agent="only-model", fast="only-model"),
        scripts={"only-model": [fail(LLMErrorKind.SERVER_ERROR)]},
    )
    gateway = gateway_for(primary, clock, sleep)

    with pytest.raises(LLMUnavailable) as raised:
        await drain(gateway.stream(user_request()))

    assert primary.models_called() == ["only-model"]
    assert [f.fallback_to for f in raised.value.attempts] == [None]


async def test_exhausted_chain_raises_unavailable_with_every_attempt(clock, sleep) -> None:
    primary = ScriptedProvider(
        scripts={
            "agent-model": [fail(LLMErrorKind.TIMEOUT)],
            "backup-model": [fail(LLMErrorKind.AUTH)],
        }
    )
    secondary = secondary_provider(**{"other-agent": [fail(LLMErrorKind.CONNECTION)]})
    gateway = gateway_for(primary, clock, sleep, fallback=secondary)

    with pytest.raises(LLMUnavailable) as raised:
        await drain(gateway.stream(user_request()))

    attempts = raised.value.attempts
    assert [(a.provider, a.model, a.error_kind) for a in attempts] == [
        ("primary", "agent-model", "timeout"),
        ("primary", "backup-model", "auth"),
        ("secondary", "other-agent", "connection"),
    ]
    assert raised.value.last_kind == "connection"


# --------------------------------------------------------------------------- refusals


async def test_refusal_falls_back_to_the_next_target_once(clock, sleep) -> None:
    primary = ScriptedProvider(scripts={"agent-model": [refuse(partial_text="I can")]})
    gateway = gateway_for(primary, clock, sleep)

    events = await drain(gateway.stream(user_request()))

    assert [type(e) for e in events] == [TextDelta, AttemptFailed, TextDelta, MessageEnd]
    failure = events[1]
    assert (failure.error_kind, failure.will_retry) == ("refusal", False)
    assert failure.fallback_to == "primary/backup-model"
    assert failure.emitted_text is True
    assert primary.models_called() == ["agent-model", "backup-model"]
    assert events[-1].stop_reason == "end_turn"
    assert events[-1].record.fallback_from == "primary/agent-model"


async def test_second_refusal_is_returned_as_the_answer_instead_of_walking_the_chain(
    clock, sleep
) -> None:
    primary = ScriptedProvider(scripts={"agent-model": [refuse()], "backup-model": [refuse()]})
    secondary = secondary_provider()
    gateway = gateway_for(primary, clock, sleep, fallback=secondary)

    events = await drain(gateway.stream(user_request()))

    assert [type(e) for e in events] == [AttemptFailed, MessageEnd]
    end = events[-1]
    assert end.stop_reason == "refusal"
    assert (end.record.status, end.record.stop_reason) == ("ok", "refusal")
    assert end.record.model == "backup-model"
    assert secondary.calls == []


async def test_refusal_with_no_next_target_is_returned_directly(clock, sleep) -> None:
    primary = ScriptedProvider(
        models=ModelMap(agent="only-model", fast="only-model"),
        scripts={"only-model": [refuse()]},
    )

    events = await drain(gateway_for(primary, clock, sleep).stream(user_request()))

    assert [type(e) for e in events] == [MessageEnd]
    assert events[0].stop_reason == "refusal"


# --------------------------------------------------------------------------- circuit breaker


async def test_breaker_opens_stays_open_half_opens_and_closes(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=0, breaker_failure_threshold=2, breaker_cooldown_s=30)
    primary = ScriptedProvider(scripts={"agent-model": [fail(LLMErrorKind.SERVER_ERROR)] * 2})
    gateway = gateway_for(primary, clock, sleep, policy=policy)
    label = "primary/agent-model"

    # Two consecutive failures reach the threshold and open the circuit.
    await drain(gateway.stream(user_request()))
    assert gateway.describe()["breakers"][label] == "closed"
    await drain(gateway.stream(user_request()))
    assert gateway.describe()["breakers"][label] == "open"

    # While open the target is skipped without being called.
    calls_before = primary.models_called().count("agent-model")
    events = await drain(gateway.stream(user_request()))
    skip = failures_in(events)[0]
    assert (skip.error_kind, skip.attempt, skip.will_retry) == ("circuit_open", 0, False)
    assert skip.fallback_to == "primary/backup-model"
    assert primary.models_called().count("agent-model") == calls_before
    assert events[-1].record.attempts == 1  # only the fallback model was actually called
    assert events[-1].record.fallback_from == label

    # Just before the cooldown ends it is still open.
    clock.advance(29_999)
    assert gateway.describe()["breakers"][label] == "open"

    # After the cooldown one probe goes through, and its success closes the circuit.
    clock.advance(1)
    assert gateway.describe()["breakers"][label] == "half_open"
    events = await drain(gateway.stream(user_request()))
    assert failures_in(events) == []
    assert events[-1].record.model == "agent-model"
    assert gateway.describe()["breakers"][label] == "closed"


async def test_failed_probe_reopens_the_circuit_for_a_full_cooldown(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=2, breaker_failure_threshold=1, breaker_cooldown_s=10)
    primary = ScriptedProvider(scripts={"agent-model": [fail(LLMErrorKind.TIMEOUT)] * 2})
    gateway = gateway_for(primary, clock, sleep, policy=policy)
    label = "primary/agent-model"

    await drain(gateway.stream(user_request()))
    assert gateway.describe()["breakers"][label] == "open"

    clock.advance(10_000)
    events = await drain(gateway.stream(user_request()))
    probe = failures_in(events)[0]
    # The probe failed, so it is not retried even though retries are configured.
    assert (probe.error_kind, probe.will_retry) == ("timeout", False)
    assert gateway.describe()["breakers"][label] == "open"
    clock.advance(9_999)
    assert gateway.describe()["breakers"][label] == "open"
    clock.advance(1)
    assert gateway.describe()["breakers"][label] == "half_open"


async def test_opening_the_breaker_mid_call_stops_further_retries(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=5, breaker_failure_threshold=2)
    primary = ScriptedProvider(scripts={"agent-model": [fail(LLMErrorKind.SERVER_ERROR)] * 6})
    gateway = gateway_for(primary, clock, sleep, policy=policy)

    events = await drain(gateway.stream(user_request()))

    on_first = [f for f in failures_in(events) if f.model == "agent-model"]
    assert [f.will_retry for f in on_first] == [True, False]
    assert primary.models_called() == ["agent-model", "agent-model", "backup-model"]


@pytest.mark.parametrize(
    "kind", [LLMErrorKind.BAD_REQUEST, LLMErrorKind.TRUNCATED], ids=["bad_request", "truncated"]
)
async def test_answers_from_a_healthy_server_do_not_trip_the_breaker(clock, sleep, kind) -> None:
    policy = ResiliencePolicy(max_retries=0, breaker_failure_threshold=1)
    primary = ScriptedProvider(scripts={"agent-model": [fail(kind)] * 4})
    gateway = gateway_for(primary, clock, sleep, policy=policy)

    for _ in range(2):
        await drain(gateway.stream(user_request()))

    assert gateway.describe()["breakers"]["primary/agent-model"] == "closed"


async def test_breakers_are_per_model_so_the_fallback_model_stays_available(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=0, breaker_failure_threshold=1)
    primary = ScriptedProvider(scripts={"agent-model": [fail(LLMErrorKind.OVERLOADED)]})
    gateway = gateway_for(primary, clock, sleep, policy=policy)

    await drain(gateway.stream(user_request()))
    events = await drain(gateway.stream(user_request()))

    states = gateway.describe()["breakers"]
    assert states["primary/agent-model"] == "open"
    assert states["primary/backup-model"] == "closed"
    assert events[-1].record.model == "backup-model"


async def test_closing_the_stream_mid_probe_frees_the_probe_slot(clock, sleep) -> None:
    policy = ResiliencePolicy(max_retries=0, breaker_failure_threshold=1, breaker_cooldown_s=1)
    primary = ScriptedProvider(
        scripts={"agent-model": [fail(LLMErrorKind.SERVER_ERROR), ok(chunks=["a", "b"])]}
    )
    gateway = gateway_for(primary, clock, sleep, policy=policy)
    await drain(gateway.stream(user_request()))
    clock.advance(1_000)

    # The caller walks away after the first delta of the probe call (an interrupted turn).
    stream = gateway.stream(user_request())
    assert isinstance(await anext(stream), TextDelta)
    await stream.aclose()

    assert primary.closed_streams == 3  # the abandoned upstream call was closed as well
    events = await drain(gateway.stream(user_request()))
    assert events[-1].record.model == "agent-model"
    assert gateway.describe()["breakers"]["primary/agent-model"] == "closed"
