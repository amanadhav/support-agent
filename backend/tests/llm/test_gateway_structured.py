"""structured(): schema-validated calls with the same resilience as streaming."""

from __future__ import annotations

from typing import Literal

import pytest
from pydantic import BaseModel

from app.contracts.domain import ChaosFlags, TextBlock, Usage
from app.contracts.llm import LLMErrorKind, LLMUnavailable
from app.llm.gateway import ResilientLLMGateway
from app.llm.policy import ResiliencePolicy
from app.llm.pricing import ModelPrice, PriceTable

from .conftest import user_request
from .fakes import ScriptedProvider, UpperBoundRandom, fail, ok, refuse


class Intent(BaseModel):
    category: Literal["policy_question", "account_action", "out_of_scope"]
    search_query: str


VALID = '{"category": "policy_question", "search_query": "refund window"}'
WRONG_ENUM = '{"category": "weather", "search_query": "refund window"}'


def gateway_for(provider: ScriptedProvider, clock, sleep) -> ResilientLLMGateway:
    prices = PriceTable({"fast-model": ModelPrice(1.0, 5.0, 0.1, 1.25)})
    return ResilientLLMGateway(
        provider,
        policy=ResiliencePolicy(max_retries=1),
        prices=prices,
        clock=clock,
        sleep=sleep,
        rng=UpperBoundRandom(),
    )


def intent_request():
    return user_request("Can I get my money back?", role="fast", purpose="intent")


async def test_returns_a_validated_instance_and_the_call_record(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"fast-model": [ok(VALID)]})

    result, record = await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert result == Intent(category="policy_question", search_query="refund window")
    assert (record.purpose, record.model, record.attempts) == ("intent", "fast-model", 1)
    assert record.call_id.startswith("call_")
    # The provider received the schema so it can enforce it natively.
    sent = provider.calls[0][1]
    assert sent.response_schema == Intent.model_json_schema()
    assert sent.role == "fast"


async def test_an_explicit_response_schema_on_the_request_is_kept(clock, sleep) -> None:
    custom = {"type": "object", "properties": {"category": {"type": "string"}}}
    provider = ScriptedProvider(scripts={"fast-model": [ok(VALID)]})
    request = intent_request().model_copy(update={"response_schema": custom})

    await gateway_for(provider, clock, sleep).structured(request, Intent)

    assert provider.calls[0][1].response_schema == custom


async def test_json_wrapped_in_a_code_fence_or_prose_is_accepted(clock, sleep) -> None:
    fenced = f"Here you go:\n```json\n{VALID}\n```"
    provider = ScriptedProvider(scripts={"fast-model": [ok(fenced)]})

    result, _ = await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert result.category == "policy_question"


async def test_validation_failure_retries_once_with_the_error_appended(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={
            "fast-model": [
                ok(WRONG_ENUM, usage=Usage(input_tokens=100, output_tokens=10)),
                ok(VALID, usage=Usage(input_tokens=150, output_tokens=12)),
            ]
        }
    )

    result, record = await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert result.category == "policy_question"
    original, repair = (request for _, request in provider.calls)
    assert len(repair.messages) == len(original.messages) + 2
    echoed, correction = repair.messages[-2], repair.messages[-1]
    assert (echoed.role, echoed.content) == ("assistant", [TextBlock(text=WRONG_ENUM)])
    assert correction.role == "user"
    assert "category" in correction.content[0].text
    assert "matches the required schema" in correction.content[0].text
    assert repair.response_schema == original.response_schema
    # Both calls were paid for, so the record adds them up.
    assert record.attempts == 2
    assert record.usage == Usage(input_tokens=250, output_tokens=22)
    assert record.cost_usd == pytest.approx((250 * 1.0 + 22 * 5.0) / 1_000_000)


async def test_second_validation_failure_raises_unavailable(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"fast-model": [ok(WRONG_ENUM), ok("not json at all")]})

    with pytest.raises(LLMUnavailable) as raised:
        await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert "did not validate against Intent" in str(raised.value)
    assert len(provider.calls) == 2
    assert raised.value.attempts == []  # no upstream attempt failed, the output was wrong


async def test_output_cut_off_by_the_token_limit_gets_the_corrective_retry(clock, sleep) -> None:
    provider = ScriptedProvider(
        scripts={"fast-model": [ok('{"category": "policy_q', stop_reason="max_tokens"), ok(VALID)]}
    )

    result, record = await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert result.search_query == "refund window"
    assert record.attempts == 2


async def test_transient_failures_are_retried_inside_a_structured_call(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"fast-model": [fail(LLMErrorKind.OVERLOADED), ok(VALID)]})

    result, record = await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert result.category == "policy_question"
    assert record.attempts == 2
    assert sleep.calls == [0.5]


async def test_exhausted_chain_raises_unavailable_with_the_attempts(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"fast-model": [fail(LLMErrorKind.RATE_LIMIT)] * 2})

    with pytest.raises(LLMUnavailable) as raised:
        await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert [a.error_kind for a in raised.value.attempts] == ["rate_limit", "rate_limit"]
    assert raised.value.last_kind == "rate_limit"


async def test_refusal_raises_unavailable_with_refusal_as_the_last_kind(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"fast-model": [refuse()]})

    with pytest.raises(LLMUnavailable) as raised:
        await gateway_for(provider, clock, sleep).structured(intent_request(), Intent)

    assert raised.value.last_kind == "refusal"
    assert raised.value.attempts[-1].model == "fast-model"


async def test_chaos_applies_to_structured_calls(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"fast-model": [ok(VALID)]})

    result, record = await gateway_for(provider, clock, sleep).structured(
        intent_request(), Intent, chaos=ChaosFlags(llm_server_error=True)
    )

    assert result.category == "policy_question"
    assert record.attempts == 2


async def test_rate_limited_fast_model_falls_back_to_the_agent_model(clock, sleep) -> None:
    provider = ScriptedProvider(scripts={"agent-model": [ok(VALID)]})

    result, record = await gateway_for(provider, clock, sleep).structured(
        intent_request(), Intent, chaos=ChaosFlags(llm_rate_limit=True)
    )

    assert result.category == "policy_question"
    assert (record.model, record.fallback_from) == ("agent-model", "primary/fast-model")
