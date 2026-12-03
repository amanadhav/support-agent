"""First-token, idle, and total timeouts. Real timers, tiny values, no waiting to speak of."""

from __future__ import annotations

from app.contracts.llm import AttemptFailed, MessageEnd, TextDelta
from app.llm.gateway import ResilientLLMGateway
from app.llm.policy import ResiliencePolicy

from .conftest import user_request
from .fakes import ScriptedProvider, UpperBoundRandom, drain, drip, hang, ok


def gateway_for(provider: ScriptedProvider, sleep, **policy: float) -> ResilientLLMGateway:
    values = {
        "first_token_timeout_s": 5.0,
        "stream_idle_timeout_s": 5.0,
        "total_timeout_s": 5.0,
        "max_retries": 0,
    }
    values.update(policy)
    return ResilientLLMGateway(
        provider, policy=ResiliencePolicy(**values), sleep=sleep, rng=UpperBoundRandom()
    )


async def test_first_token_timeout_fails_the_attempt_and_falls_back(sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [hang()]})
    gateway = gateway_for(provider, sleep, first_token_timeout_s=0.02)

    events = await drain(gateway.stream(user_request()))

    failure = events[0]
    assert isinstance(failure, AttemptFailed)
    assert failure.error_kind == "timeout"
    assert "first token" in failure.message
    assert failure.emitted_text is False
    assert failure.fallback_to == "primary/backup-model"
    assert isinstance(events[-1], MessageEnd)
    assert events[-1].record.model == "backup-model"
    assert provider.closed_streams == 2  # the hung upstream call was cancelled and closed


async def test_idle_timeout_after_some_text_reports_emitted_text(sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [hang(after_text="Let me check")]})
    gateway = gateway_for(provider, sleep, stream_idle_timeout_s=0.02)

    events = await drain(gateway.stream(user_request()))

    assert isinstance(events[0], TextDelta)
    failure = events[1]
    assert isinstance(failure, AttemptFailed)
    assert failure.error_kind == "timeout"
    assert "next event" in failure.message
    assert failure.emitted_text is True
    assert events[-1].record.fallback_from == "primary/agent-model"


async def test_total_timeout_cuts_off_a_stream_that_never_finishes(sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [drip(0.005)]})
    gateway = gateway_for(provider, sleep, total_timeout_s=0.05)

    events = await drain(gateway.stream(user_request()))

    failure = next(event for event in events if isinstance(event, AttemptFailed))
    assert failure.error_kind == "timeout"
    assert "total timeout" in failure.message
    assert failure.emitted_text is True
    assert isinstance(events[-1], MessageEnd)


async def test_timeouts_are_retried_like_any_transient_failure(sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [hang(), ok("Second try worked.")]})
    gateway = gateway_for(provider, sleep, first_token_timeout_s=0.02, max_retries=1)

    events = await drain(gateway.stream(user_request()))

    failure = events[0]
    assert isinstance(failure, AttemptFailed)
    assert (failure.error_kind, failure.will_retry) == ("timeout", True)
    assert sleep.calls == [0.5]
    assert events[-1].record.model == "agent-model"
    assert events[-1].record.attempts == 2


async def test_a_slow_but_steady_stream_is_not_cut_off_by_the_idle_timeout(sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [ok(chunks=["one ", "two ", "three"])]})
    gateway = gateway_for(provider, sleep, first_token_timeout_s=0.5, stream_idle_timeout_s=0.5)

    events = await drain(gateway.stream(user_request()))

    assert [type(e) for e in events] == [TextDelta, TextDelta, TextDelta, MessageEnd]
