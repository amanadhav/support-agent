"""CrmToolRegistry: the ToolRegistry the agent calls.

One pipeline for every tool call, in this order:

1. unknown tool        -> error UNKNOWN_TOOL
2. input validation    -> error INVALID_INPUT, with wording the model can act on
3. gates               -> denied (identity, customer match, PIN level)
4. simulated latency   -> TOOLS_LATENCY_MS with jitter, plus chaos tool_slow_ms
5. attempts            -> chaos failure injection, per-attempt timeout, the tool itself,
                          and retries with backoff for transient upstream failures
6. result              -> attempts and latency_ms stamped on the ToolResult

CRM state is scoped to the conversation: every session gets its own MockCrm, seeded from
the same demo data on first use and kept in a bounded LRU map, so one visitor's refund or
cancellation never changes what the next visitor sees.

Tools apply their side effects to ctx.session and mirror them on the result. execute()
never raises for anything a tool does: the worst case is an error result the model can
explain. Only cancellation passes through, so an interrupted turn stops promptly.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.contracts.api import DemoAccount
from app.contracts.domain import ChaosFlags, SessionState
from app.contracts.interfaces import ActionOutcome, ProgressFn, ToolContext, ToolResult
from app.contracts.llm import ToolSpec
from app.core.clock import monotonic_ms

from . import specs
from .account import get_contract_status, get_subscription
from .actions import CHECKING, cancel_pending, execute_action
from .chaos import injected_failure
from .crm import MockCrm
from .deps import ToolDeps
from .docs import search_tier, search_tier_docs
from .errors import ErrorCode, UpstreamFailure
from .escalation import escalate_to_human
from .gates import Gate, require_action_clearance, require_verified_customer
from .identity import verify_identity
from .inputs import (
    ACTION_CALL_ADAPTER,
    CustomerLookupInput,
    EscalateInput,
    SearchTierDocsInput,
    VerifyIdentityInput,
    describe_problems,
)
from .pin_attempts import PinAttemptTracker
from .results import failed
from .retry import RetryPolicy
from .settings import ToolsSettings

logger = logging.getLogger(__name__)

Sleep = Callable[[float], Awaitable[None]]
Timer = Callable[[], float]
Handler = Callable[[Any, ToolContext, ToolDeps], Awaitable[ToolResult]]
CrmFactory = Callable[[], MockCrm]

DEFAULT_MAX_SESSIONS = 500


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    parser: TypeAdapter[Any]
    handler: Handler
    opening: Callable[[Any, ToolContext], str]  # first progress message, shown while waiting
    upstream: str  # the system the tool talks to, for failure messages
    gate: Gate | None = None
    latency_weight: float = 1.0  # share of TOOLS_LATENCY_MS this tool simulates


def _docs_opening(call: SearchTierDocsInput, ctx: ToolContext) -> str:
    tier = search_tier(call, ctx)
    return f"Searching the {tier.value.capitalize()} tier guide" if tier else "Searching policies"


TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    ToolDefinition(
        name=specs.VERIFY_IDENTITY,
        parser=TypeAdapter(VerifyIdentityInput),
        handler=verify_identity,
        opening=lambda call, ctx: "Looking up the account",
        upstream="The identity service",
    ),
    ToolDefinition(
        name=specs.GET_SUBSCRIPTION,
        parser=TypeAdapter(CustomerLookupInput),
        handler=get_subscription,
        opening=lambda call, ctx: "Fetching plan and billing history",
        upstream="The billing system",
        gate=require_verified_customer,
    ),
    ToolDefinition(
        name=specs.GET_CONTRACT_STATUS,
        parser=TypeAdapter(CustomerLookupInput),
        handler=get_contract_status,
        opening=lambda call, ctx: "Checking contract terms",
        upstream="The contract system",
        gate=require_verified_customer,
    ),
    ToolDefinition(
        name=specs.SEARCH_TIER_DOCS,
        parser=TypeAdapter(SearchTierDocsInput),
        handler=search_tier_docs,
        opening=_docs_opening,
        upstream="The policy library",
        latency_weight=0.25,  # the retriever brings its own real latency
    ),
    ToolDefinition(
        name=specs.EXECUTE_ACTION,
        parser=ACTION_CALL_ADAPTER,
        handler=execute_action,
        opening=lambda call, ctx: CHECKING[call.action],
        upstream="The account system",
        gate=require_action_clearance,
        latency_weight=1.5,
    ),
    ToolDefinition(
        name=specs.ESCALATE_TO_HUMAN,
        parser=TypeAdapter(EscalateInput),
        handler=escalate_to_human,
        opening=lambda call, ctx: "Opening a support ticket",
        upstream="The ticketing system",
        latency_weight=0.75,
    ),
)


@dataclass
class _Run:
    """Counts the attempts of one execute() call, including when it ends in an exception."""

    attempts: int = 0


class CrmToolRegistry:
    def __init__(
        self,
        crm_factory: CrmFactory,
        settings: ToolsSettings | None = None,
        *,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
        timer: Timer = monotonic_ms,
    ) -> None:
        if max_sessions < 1:
            raise ValueError("max_sessions must be at least 1")
        self._crm_factory = crm_factory
        self._max_sessions = max_sessions
        self._crms: OrderedDict[str, MockCrm] = OrderedDict()
        self._settings = settings or ToolsSettings()
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._timer = timer
        self._pins = PinAttemptTracker()
        self._retry = RetryPolicy(
            max_retries=self._settings.max_retries,
            backoff_ms=self._settings.retry_backoff_ms,
            backoff_max_ms=self._settings.retry_backoff_max_ms,
        )
        self._tools = {definition.name: definition for definition in TOOL_DEFINITIONS}

    def crm_for(self, session_id: str) -> MockCrm:
        """The CRM of one conversation, seeded fresh on first use.

        The least recently used session is dropped past max_sessions, so memory stays
        bounded. An evicted conversation that comes back starts from the seed again.
        """
        crm = self._crms.get(session_id)
        if crm is None:
            crm = self._crm_factory()
            self._crms[session_id] = crm
            while len(self._crms) > self._max_sessions:
                self._crms.popitem(last=False)
        else:
            self._crms.move_to_end(session_id)
        return crm

    def session_count(self) -> int:
        return len(self._crms)

    def specs(self, session: SessionState) -> list[ToolSpec]:
        """The same six tools for every session, in a fixed order.

        Access is enforced by the gates, not by hiding tools, and a tool list that never
        changes keeps the model's cached prompt prefix valid across the conversation.
        Copies are returned so a provider adapter may reshape a schema in place.
        """
        return [spec.model_copy(deep=True) for spec in specs.TOOL_SPECS]

    async def execute(self, name: str, tool_input: dict[str, Any], ctx: ToolContext) -> ToolResult:
        started = self._timer()
        run = _Run()
        try:
            result = await self._dispatch(name, tool_input, ctx, run)
        except Exception:
            # A bug in a tool must not take the whole turn down with it.
            logger.exception("Tool %s raised an unexpected error", name)
            result = failed(
                ErrorCode.INTERNAL_ERROR,
                "The tool hit an unexpected problem and may not have completed. Do not "
                "assume the request went through. Tell the customer and offer to escalate.",
            )
        return result.model_copy(
            update={
                "attempts": max(1, run.attempts),
                "latency_ms": round(self._timer() - started, 2),
            }
        )

    def cancel_pending(self, session: SessionState) -> ActionOutcome | None:
        """Drop the pending action because the customer declined. None when nothing waits."""
        return cancel_pending(session)

    def demo_accounts(self) -> list[DemoAccount]:
        """The seeded scenarios, independent of any conversation's changes."""
        return self._crm_factory().demo_accounts()

    def reset(self) -> None:
        """Drop every conversation's CRM state and forget wrong PIN attempts."""
        self._crms.clear()
        self._pins.clear()

    # ------------------------------------------------------------------ pipeline

    async def _dispatch(
        self, name: str, tool_input: dict[str, Any], ctx: ToolContext, run: _Run
    ) -> ToolResult:
        definition = self._tools.get(name) if isinstance(name, str) else None
        if definition is None:
            return failed(
                ErrorCode.UNKNOWN_TOOL,
                f"There is no tool named {str(name)[:64]!r}. Available tools: "
                f"{', '.join(self._tools)}.",
            )
        try:
            call = definition.parser.validate_python(tool_input)
        except ValidationError as exc:
            return failed(
                ErrorCode.INVALID_INPUT,
                f"Invalid input for {name}. {describe_problems(exc)}. Fix the input and "
                "call the tool again.",
            )
        deps = ToolDeps(
            crm=self.crm_for(ctx.session.session_id), settings=self._settings, pins=self._pins
        )
        if definition.gate is not None:
            refusal = definition.gate(call, ctx.session, deps)
            if refusal is not None:
                return refusal

        ctx = replace(ctx, progress=_best_effort(ctx.progress))
        await ctx.progress(definition.opening(call, ctx), 0.2)
        await self._simulate_latency(definition, ctx.chaos)
        return await self._run_with_retries(definition, call, ctx, deps, run)

    async def _simulate_latency(self, definition: ToolDefinition, chaos: ChaosFlags) -> None:
        jitter = self._settings.latency_jitter
        base_ms = self._settings.latency_ms * definition.latency_weight
        delay_ms = base_ms * self._rng.uniform(1 - jitter, 1 + jitter) + chaos.tool_slow_ms
        if delay_ms > 0:
            await self._sleep(delay_ms / 1000.0)

    async def _run_with_retries(
        self, definition: ToolDefinition, call: Any, ctx: ToolContext, deps: ToolDeps, run: _Run
    ) -> ToolResult:
        max_attempts = self._retry.max_attempts
        while True:
            run.attempts += 1
            try:
                return await self._attempt(definition, call, ctx, deps, run.attempts)
            except UpstreamFailure as failure:
                logger.warning(
                    "Tool %s attempt %d of %d failed with %s: %s",
                    definition.name,
                    run.attempts,
                    max_attempts,
                    failure.code.value,
                    failure.message,
                )
                if run.attempts >= max_attempts:
                    return failed(
                        failure.code,
                        f"{definition.upstream} did not answer after {run.attempts} "
                        f"attempt{'' if run.attempts == 1 else 's'}. Nothing was changed. "
                        "Tell the customer there is a temporary problem and offer to try "
                        "again in a moment.",
                        retryable=True,
                    )
                await ctx.progress(f"Retrying, attempt {run.attempts + 1} of {max_attempts}", None)
                await self._sleep(self._retry.delay_s(run.attempts, self._rng))

    async def _attempt(
        self,
        definition: ToolDefinition,
        call: Any,
        ctx: ToolContext,
        deps: ToolDeps,
        attempt: int,
    ) -> ToolResult:
        failure = injected_failure(ctx.chaos, definition.name, attempt)
        if failure is not None:
            raise failure
        budget_ms = self._settings.attempt_timeout_ms
        try:
            async with asyncio.timeout(budget_ms / 1000.0 if budget_ms else None):
                return await definition.handler(call, ctx, deps)
        except TimeoutError as exc:
            raise UpstreamFailure(
                ErrorCode.UPSTREAM_TIMEOUT, f"{definition.upstream} did not answer in time."
            ) from exc


def _best_effort(progress: ProgressFn) -> ProgressFn:
    """Progress is cosmetic: a failing listener must not fail, or half-finish, a tool."""

    async def report(message: str, pct: float | None = None) -> None:
        try:
            await progress(message, pct)
        except Exception:
            logger.warning("Progress callback failed", exc_info=True)

    return report
