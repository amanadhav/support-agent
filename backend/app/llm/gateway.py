"""Resilient entry point for every model call in the product.

One call walks a chain of targets (provider and model pairs): the primary provider with
the model for the request role, then the same provider's fallback agent model (agent role
only), then the fallback provider when one is configured. A fast-role call with no fallback
provider falls back to the same provider's agent model instead, so intent and verification
calls always have a second hop. Each target is guarded by a
circuit breaker and gets attempts with a first-token timeout, an idle timeout between
stream events, and a total timeout. Transient failures retry with exponential backoff and
full jitter, everything else moves down the chain.

What callers can rely on:

* Every failed attempt is reported as an `AttemptFailed` event before the retry or the
  fallback starts. When `emitted_text` is true the text deltas of that attempt must be
  discarded. Tool events of a failed attempt are void as well: run tools only from the
  blocks in `MessageEnd.content`.
* A successful call ends with exactly one `MessageEnd` whose record is complete.
* A refusal is a model decision, not an outage. The first refusal falls back to the next
  target once. If that target declines too, or there is none, the refusal is returned as
  the final `MessageEnd` with `stop_reason == "refusal"`.
* `LLMUnavailable` carries every `AttemptFailed` of the call once the chain is exhausted.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.contracts.domain import ChaosFlags, LLMCallRecord, Message, TextBlock, Usage
from app.contracts.interfaces import LLMProvider
from app.contracts.llm import (
    RETRYABLE_KINDS,
    AttemptFailed,
    LLMError,
    LLMErrorKind,
    LLMRequest,
    LLMStreamEvent,
    LLMUnavailable,
    MessageEnd,
    TextDelta,
)
from app.core.clock import monotonic_ms
from app.core.ids import new_id

from .breaker import CircuitBreaker
from .chaos import planned_fault
from .policy import ResiliencePolicy
from .pricing import PriceTable
from .providers.base import AGENT_FALLBACK_ROLE

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
Clock = Callable[[], float]  # monotonic milliseconds
Sleep = Callable[[float], Awaitable[None]]  # seconds

# Failures that say something about the health of a target. A 400, a refusal, or a
# truncated output is still an answer from a server that is up.
_BREAKER_KINDS = RETRYABLE_KINDS | {LLMErrorKind.AUTH}
_MAX_VALIDATION_ERRORS = 5


@dataclass(frozen=True)
class Target:
    """One hop of the fallback chain."""

    provider: LLMProvider
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider.name}/{self.model}"


@dataclass
class _Outcome:
    """How one upstream attempt ended."""

    end: MessageEnd | None = None
    error: LLMError | None = None
    emitted_text: bool = False
    first_event_ms: float | None = None
    injected: bool = False  # chaos fault: never touches the breaker
    unexpected: bool = False  # adapter bug: retrying the same target cannot help


class ResilientLLMGateway:
    """Implements `LLMGateway` over one primary and one optional fallback provider.

    Timeouts are enforced with event-loop timers. The injected clock drives measurements
    and breaker cooldowns, the injected sleep drives backoff and simulated chaos delays,
    and the injected random source drives jitter, so tests run instantly and repeatably.
    """

    def __init__(
        self,
        primary: LLMProvider,
        *,
        fallback: LLMProvider | None = None,
        policy: ResiliencePolicy | None = None,
        prices: PriceTable | None = None,
        clock: Clock = monotonic_ms,
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
        mock: bool = False,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._policy = policy or ResiliencePolicy()
        self._prices = prices or PriceTable()
        self._clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._mock = mock
        self._breakers: dict[str, CircuitBreaker] = {}

    # ------------------------------------------------------------------ streaming

    async def stream(
        self, request: LLMRequest, *, chaos: ChaosFlags | None = None
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        started_ms = self._clock()
        chain = self._chain(request.role)
        failures: list[AttemptFailed] = []
        calls_made = 0
        refusal_fallback_used = False

        for index, target in enumerate(chain):
            next_label = chain[index + 1].label if index + 1 < len(chain) else None
            breaker = self._breaker_for(target)
            attempt = 0
            transient_retries = 0
            truncation_retry_used = False

            while True:
                if not breaker.allow():
                    failure = AttemptFailed(
                        provider=target.provider.name,
                        model=target.model,
                        attempt=attempt,
                        error_kind=LLMErrorKind.CIRCUIT_OPEN.value,
                        message=f"circuit open for {target.label}, skipping it",
                        fallback_to=next_label,
                    )
                    failures.append(failure)
                    yield failure
                    break

                attempt += 1
                calls_made += 1
                outcome = _Outcome()
                fault = planned_fault(
                    chaos,
                    target_index=index,
                    attempt=attempt,
                    timeout_delay_s=self._policy.chaos_timeout_delay_s,
                )
                try:
                    if fault is not None:
                        outcome.injected = True
                        if fault.delay_s > 0:
                            await self._sleep(fault.delay_s)
                        outcome.error = LLMError(
                            fault.kind,
                            fault.message,
                            provider=target.provider.name,
                            model=target.model,
                        )
                    else:
                        async with aclosing(self._attempt(target, request, outcome)) as events:
                            async for event in events:
                                yield event
                except BaseException:
                    # The consumer closed the stream or the task was cancelled mid-attempt.
                    breaker.release()
                    raise

                if outcome.end is not None:
                    breaker.record_success()
                    end = outcome.end
                    falls_back = (
                        end.stop_reason == "refusal"
                        and not refusal_fallback_used
                        and next_label is not None
                    )
                    if not falls_back:
                        yield self._complete(
                            end,
                            target=target,
                            first=chain[0],
                            request=request,
                            started_ms=started_ms,
                            calls_made=calls_made,
                            first_event_ms=outcome.first_event_ms,
                        )
                        return
                    refusal_fallback_used = True
                    failure = AttemptFailed(
                        provider=target.provider.name,
                        model=target.model,
                        attempt=attempt,
                        error_kind=LLMErrorKind.REFUSAL.value,
                        message="the model declined to answer",
                        fallback_to=next_label,
                        emitted_text=outcome.emitted_text,
                    )
                    failures.append(failure)
                    yield failure
                    break

                error = outcome.error
                assert error is not None  # _attempt always records an end or an error
                if outcome.injected or outcome.unexpected:
                    breaker.release()
                elif error.kind in _BREAKER_KINDS:
                    breaker.record_failure()
                else:
                    breaker.record_success()

                delay_s: float | None = None
                if outcome.unexpected:
                    pass
                elif error.kind is LLMErrorKind.TRUNCATED:
                    if not truncation_retry_used:
                        truncation_retry_used = True
                        delay_s = 0.0
                elif (
                    error.retryable
                    and transient_retries < self._policy.max_retries
                    and breaker.state == "closed"
                ):
                    transient_retries += 1
                    delay_s = self._policy.backoff_s(
                        transient_retries, retry_after_s=error.retry_after_s, rng=self._rng
                    )

                will_retry = delay_s is not None
                failure = AttemptFailed(
                    provider=target.provider.name,
                    model=target.model,
                    attempt=attempt,
                    error_kind=error.kind.value,
                    message=error.message,
                    will_retry=will_retry,
                    retry_in_ms=round(delay_s * 1000.0, 1) if delay_s is not None else None,
                    fallback_to=None if will_retry else next_label,
                    emitted_text=outcome.emitted_text,
                )
                failures.append(failure)
                log.warning(
                    "llm attempt failed: target=%s attempt=%d kind=%s retry=%s next=%s",
                    target.label,
                    attempt,
                    error.kind.value,
                    will_retry,
                    failure.fallback_to,
                )
                yield failure
                if delay_s is None:
                    break
                if delay_s > 0:
                    await self._sleep(delay_s)

        raise LLMUnavailable(
            f"all {len(chain)} model target(s) failed for purpose {request.purpose!r}",
            attempts=failures,
        )

    async def _attempt(
        self, target: Target, request: LLMRequest, outcome: _Outcome
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """One upstream call. Yields its events and records how it ended in `outcome`."""
        upstream = target.provider.stream(request, model=target.model)
        try:
            async with aclosing(self._guarded(upstream, target)) as events:
                async for event in events:
                    if isinstance(event, MessageEnd):
                        outcome.end = event
                        return
                    if outcome.first_event_ms is None:
                        outcome.first_event_ms = self._clock()
                    if isinstance(event, TextDelta):
                        outcome.emitted_text = True
                    yield event
        except LLMError as exc:
            outcome.error = exc
            return
        except Exception as exc:
            log.exception("unexpected failure in provider %s", target.label)
            outcome.unexpected = True
            outcome.error = LLMError(
                LLMErrorKind.SERVER_ERROR,
                f"unexpected provider failure: {type(exc).__name__}: {exc}",
                provider=target.provider.name,
                model=target.model,
            )
            return
        outcome.error = LLMError(
            LLMErrorKind.CONNECTION,
            "the stream ended without a final message",
            provider=target.provider.name,
            model=target.model,
        )

    async def _guarded(
        self, upstream: AsyncIterator[LLMStreamEvent], target: Target
    ) -> AsyncGenerator[LLMStreamEvent, None]:
        """Relay `upstream` and enforce the first-token, idle, and total timeouts."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._policy.total_timeout_s
        limit_s, waiting_for = self._policy.first_token_timeout_s, "the first token"
        iterator = upstream.__aiter__()
        try:
            while True:
                remaining_s = deadline - loop.time()
                if remaining_s <= 0:
                    raise self._timeout(
                        target, f"exceeded the total timeout of {self._policy.total_timeout_s:g}s"
                    )
                try:
                    event = await asyncio.wait_for(
                        anext(iterator), timeout=min(limit_s, remaining_s)
                    )
                except StopAsyncIteration:
                    return
                except TimeoutError:
                    if limit_s <= remaining_s:
                        detail = f"no event for {limit_s:g}s while waiting for {waiting_for}"
                    else:
                        detail = f"exceeded the total timeout of {self._policy.total_timeout_s:g}s"
                    raise self._timeout(target, detail) from None
                limit_s, waiting_for = self._policy.stream_idle_timeout_s, "the next event"
                yield event
        finally:
            close = getattr(iterator, "aclose", None)
            if close is not None:
                await close()

    @staticmethod
    def _timeout(target: Target, detail: str) -> LLMError:
        return LLMError(
            LLMErrorKind.TIMEOUT, detail, provider=target.provider.name, model=target.model
        )

    def _complete(
        self,
        end: MessageEnd,
        *,
        target: Target,
        first: Target,
        request: LLMRequest,
        started_ms: float,
        calls_made: int,
        first_event_ms: float | None,
    ) -> MessageEnd:
        """Fill in the parts of the call record only the gateway knows."""
        ttft_ms = None if first_event_ms is None else round(first_event_ms - started_ms, 1)
        record = end.record.model_copy(
            update={
                "call_id": new_id("call"),
                "purpose": request.purpose,
                "provider": target.provider.name,
                "model": target.model,
                "status": "ok",
                "attempts": calls_made,
                "ttft_ms": ttft_ms,
                "latency_ms": round(self._clock() - started_ms, 1),
                "cost_usd": self._prices.estimate_cost(target.model, end.record.usage),
                "stop_reason": end.stop_reason,
                "error_kind": None,
                "fallback_from": None if target.label == first.label else first.label,
            }
        )
        return end.model_copy(update={"record": record})

    # ------------------------------------------------------------------ structured calls

    async def structured(
        self, request: LLMRequest, schema: type[T], *, chaos: ChaosFlags | None = None
    ) -> tuple[T, LLMCallRecord]:
        prepared = request.model_copy(
            update={"response_schema": request.response_schema or schema.model_json_schema()}
        )
        failures: list[AttemptFailed] = []

        first = await self._final_message(prepared, chaos, failures)
        parsed, problem = _parse(schema, first)
        if parsed is not None:
            return parsed, first.record

        # One corrective retry: show the model its reply and what was wrong with it.
        correction = (
            f"Your previous reply could not be used: {problem}. "
            "Reply again with only a JSON object that matches the required schema."
        )
        previous = _text_of(first)
        repair_messages = list(prepared.messages)
        if previous:
            repair_messages.append(Message(role="assistant", content=[TextBlock(text=previous)]))
        repair_messages.append(Message(role="user", content=[TextBlock(text=correction)]))
        second = await self._final_message(
            prepared.model_copy(update={"messages": repair_messages}), chaos, failures
        )
        parsed, problem = _parse(schema, second)
        if parsed is not None:
            return parsed, _merge_records(first.record, second.record)
        raise LLMUnavailable(
            f"structured output for purpose {request.purpose!r} did not validate against "
            f"{schema.__name__} after one corrective retry: {problem}",
            attempts=failures,
        )

    async def _final_message(
        self, request: LLMRequest, chaos: ChaosFlags | None, failures: list[AttemptFailed]
    ) -> MessageEnd:
        """Run one streamed call to its end. Collects failures across corrective retries."""
        end: MessageEnd | None = None
        try:
            async for event in self.stream(request, chaos=chaos):
                if isinstance(event, AttemptFailed):
                    failures.append(event)
                elif isinstance(event, MessageEnd):
                    end = event
        except LLMUnavailable as exc:
            raise LLMUnavailable(str(exc), attempts=list(failures)) from exc
        assert end is not None  # stream() either ends with MessageEnd or raises
        if end.stop_reason == "refusal":
            failures.append(
                AttemptFailed(
                    provider=end.record.provider,
                    model=end.record.model,
                    attempt=1,
                    error_kind=LLMErrorKind.REFUSAL.value,
                    message="the model declined to answer",
                )
            )
            raise LLMUnavailable(
                f"the model declined the structured request for purpose {request.purpose!r}",
                attempts=list(failures),
            )
        return end

    # ------------------------------------------------------------------ introspection

    def describe(self) -> dict[str, Any]:
        """Provider chain, models per role, pricing, and breaker state for /api/config."""
        chains = {
            role: [target.label for target in self._chain(role)] for role in ("agent", "fast")
        }
        targets = {t.label: t for role in ("agent", "fast") for t in self._chain(role)}
        return {
            "mock": self._mock,
            "provider": self._primary.name,
            "fallback_provider": self._fallback.name if self._fallback else None,
            "models": {
                "agent": self._primary.model_for("agent"),
                "fast": self._primary.model_for("fast"),
                "agent_fallback": self._primary.model_for(AGENT_FALLBACK_ROLE),
            },
            "chain": chains,
            "pricing": self._prices.describe(sorted({t.model for t in targets.values()})),
            "resilience": {
                "first_token_timeout_s": self._policy.first_token_timeout_s,
                "stream_idle_timeout_s": self._policy.stream_idle_timeout_s,
                "total_timeout_s": self._policy.total_timeout_s,
                "max_retries": self._policy.max_retries,
                "backoff_base_s": self._policy.backoff_base_s,
                "backoff_cap_s": self._policy.backoff_cap_s,
                "breaker_failure_threshold": self._policy.breaker_failure_threshold,
                "breaker_cooldown_s": self._policy.breaker_cooldown_s,
            },
            "breakers": {
                label: self._breaker_for(target).state for label, target in targets.items()
            },
        }

    # ------------------------------------------------------------------ internals

    def _chain(self, role: str) -> list[Target]:
        candidates = [Target(self._primary, self._primary.model_for(role))]
        if role == "agent":
            candidates.append(Target(self._primary, self._primary.model_for(AGENT_FALLBACK_ROLE)))
        elif self._fallback is None:
            # A fast call (intent, verification) with no fallback provider still gets a
            # second hop: the same provider's agent model, which is up when only the fast
            # model is rate limited or overloaded.
            candidates.append(Target(self._primary, self._primary.model_for("agent")))
        if self._fallback is not None:
            candidates.append(Target(self._fallback, self._fallback.model_for(role)))
        chain: list[Target] = []
        for candidate in candidates:
            if all(candidate.label != known.label for known in chain):
                chain.append(candidate)
        return chain

    def _breaker_for(self, target: Target) -> CircuitBreaker:
        # Keyed per provider and model: rate limits and overloads are per model, so a
        # struggling agent model must not block the same provider's fallback model.
        breaker = self._breakers.get(target.label)
        if breaker is None:
            breaker = CircuitBreaker(
                failure_threshold=self._policy.breaker_failure_threshold,
                cooldown_ms=self._policy.breaker_cooldown_s * 1000.0,
                clock=self._clock,
            )
            self._breakers[target.label] = breaker
        return breaker


# ---------------------------------------------------------------------- structured helpers


def _text_of(end: MessageEnd) -> str:
    return "".join(block.text for block in end.content if isinstance(block, TextBlock)).strip()


def _json_payload(text: str) -> str:
    """The JSON object inside a reply.

    Endpoints without schema enforcement like to wrap it in a code fence or a sentence.
    """
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


def _parse(schema: type[T], end: MessageEnd) -> tuple[T | None, str]:
    """Validate the final text against `schema`. Returns the instance or a short problem."""
    text = _text_of(end)
    if not text:
        reason = "the output was cut off" if end.stop_reason == "max_tokens" else "it was empty"
        return None, reason
    try:
        return schema.model_validate_json(_json_payload(text)), ""
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_input=False)
        details = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'reply'}: {error['msg']}"
            for error in errors[:_MAX_VALIDATION_ERRORS]
        )
        return None, details


def _merge_records(first: LLMCallRecord, second: LLMCallRecord) -> LLMCallRecord:
    """One record for a structured call that needed its corrective retry."""
    usage = Usage(
        input_tokens=first.usage.input_tokens + second.usage.input_tokens,
        output_tokens=first.usage.output_tokens + second.usage.output_tokens,
        cache_read_tokens=first.usage.cache_read_tokens + second.usage.cache_read_tokens,
        cache_write_tokens=first.usage.cache_write_tokens + second.usage.cache_write_tokens,
    )
    return second.model_copy(
        update={
            "attempts": first.attempts + second.attempts,
            "latency_ms": round(first.latency_ms + second.latency_ms, 1),
            "usage": usage,
            "cost_usd": round(first.cost_usd + second.cost_usd, 8),
        }
    )
