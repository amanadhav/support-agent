"""Export the contract as JSON Schema and regenerate the canonical event fixtures.

Run from backend/:  uv run python -m scripts.export_contracts

Outputs (repo root):
  contracts/events.schema.json     JSON Schema for every event and REST model
  contracts/fixtures/*.jsonl       one valid event stream per scenario, one event per line

The frontend generates its TypeScript types from the schema and replays the fixtures in
mock mode. Backend tests assert that the committed files match this script's output.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from app.contracts import CONTRACT_VERSION, api, domain, events
from app.contracts.domain import (
    Channel,
    Citation,
    Confidence,
    ConfidenceBand,
    CustomerContext,
    DisplayMessage,
    FallbackRecord,
    GuardrailRecord,
    LLMCallRecord,
    PendingAction,
    PromptTrace,
    RetrievalResult,
    RetrievedChunk,
    Span,
    Tier,
    ToolCallRecord,
    Trace,
    TurnTotals,
    Usage,
    VerificationLevel,
    VerificationRecord,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = REPO_ROOT / "contracts"
T0 = datetime(2026, 1, 15, 17, 0, 0, tzinfo=UTC)
T0_MS = T0.timestamp() * 1000


# --------------------------------------------------------------------------- schema


def build_schema() -> dict[str, Any]:
    models: dict[str, Any] = {
        "AgentEvent": events.AgentEvent,
        "VoiceClientMessage": events.VoiceClientMessage,
        "ChatStreamRequest": api.ChatStreamRequest,
        "SessionSnapshot": api.SessionSnapshot,
        "InterruptRequest": api.InterruptRequest,
        "InterruptResponse": api.InterruptResponse,
        "HealthResponse": api.HealthResponse,
        "ConfigResponse": api.ConfigResponse,
        "Trace": domain.Trace,
        "ChaosFlags": domain.ChaosFlags,
    }
    defs: dict[str, Any] = {}
    roots: dict[str, Any] = {}
    for name, model in models.items():
        schema = TypeAdapter(model).json_schema(ref_template="#/$defs/{model}")
        defs.update(schema.pop("$defs", {}))
        if isinstance(model, type) and issubclass(model, BaseModel):
            defs[name] = schema
            roots[name] = {"$ref": f"#/$defs/{name}"}
        else:
            roots[name] = schema
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Nimbus support agent contract",
        "version": CONTRACT_VERSION,
        "type": "object",
        "properties": roots,
        "$defs": dict(sorted(defs.items())),
    }


# --------------------------------------------------------------------------- fixture helpers


class Stream:
    """Collects events for one scenario and stamps seq, ts, and turn_id like a real emitter."""

    def __init__(self, turn_id: str) -> None:
        self.turn_id = turn_id
        self.items: list[events.EventBase] = []
        self.clock_ms = 0.0

    def add(self, event: events.EventBase, *, after_ms: float = 20.0) -> None:
        self.clock_ms += after_ms
        event.seq = len(self.items) + 1
        event.ts = T0_MS + self.clock_ms
        if not isinstance(event, events.SessionEvent):
            event.turn_id = self.turn_id
        self.items.append(event)

    def step(
        self,
        step_id: str,
        kind: str,
        label: str,
        status: str,
        *,
        detail: str | None = None,
        latency_ms: float | None = None,
        after_ms: float = 20.0,
    ) -> None:
        self.add(
            events.StepEvent(
                step_id=step_id,
                kind=kind,  # type: ignore[arg-type]
                label=label,
                status=status,  # type: ignore[arg-type]
                detail=detail,
                latency_ms=latency_ms,
            ),
            after_ms=after_ms,
        )

    def say(self, message_id: str, text: str, *, chunk: int = 18) -> None:
        for start in range(0, len(text), chunk):
            self.add(
                events.MessageDelta(message_id=message_id, text=text[start : start + chunk]),
                after_ms=35.0,
            )

    def dump(self) -> str:
        return "\n".join(e.model_dump_json() for e in self.items) + "\n"


def at(ms: float) -> datetime:
    return T0 + timedelta(milliseconds=ms)


def user_msg(turn_id: str, text: str, channel: Channel = Channel.CHAT) -> DisplayMessage:
    return DisplayMessage(
        id=f"msg_user_{turn_id}",
        role="user",
        text=text,
        channel=channel,
        turn_id=turn_id,
        created_at=T0,
    )


BOB = CustomerContext(
    customer_id="cus_bob",
    name="Bob Tran",
    email="bob@startup.example",
    company="Launchpad Labs",
    tier=Tier.PRO,
    verification=VerificationLevel.EMAIL,
)

REFUND_CHUNKS = [
    RetrievedChunk(
        chunk_id="refunds-and-cancellations-02-a1b2c3",
        doc_id="refunds-and-cancellations",
        title="Refunds and cancellations",
        section="Refund windows by plan",
        tier="all",
        text="Pro plans can be refunded in full within 30 days of the charge. After 30 days ...",
        rank=1,
        score=0.0325,
        dense_score=0.81,
        sparse_score=11.4,
    ),
    RetrievedChunk(
        chunk_id="pro-tier-guide-04-d4e5f6",
        doc_id="pro-tier-guide",
        title="Pro tier guide",
        section="Billing corrections",
        tier="pro",
        text="Duplicate charges on Pro are reversed to the original payment method within ...",
        rank=2,
        score=0.0318,
        dense_score=0.74,
        sparse_score=8.9,
    ),
]

HIGH_CONFIDENCE = Confidence(
    band=ConfidenceBand.HIGH,
    score=0.81,
    high_threshold=0.66,
    low_threshold=0.57,
    reason="Top passage similarity 0.81 is above the high threshold 0.66",
)


def llm_record(
    call_id: str,
    purpose: str,
    model: str,
    *,
    tokens_in: int,
    tokens_out: int,
    cost: float,
    latency: float,
    ttft: float | None = None,
    start: float = 0.0,
    stop_reason: str = "end_turn",
) -> LLMCallRecord:
    return LLMCallRecord(
        call_id=call_id,
        purpose=purpose,
        provider="anthropic",
        model=model,
        status="ok",
        ttft_ms=ttft,
        latency_ms=latency,
        usage=Usage(input_tokens=tokens_in, output_tokens=tokens_out, cache_read_tokens=1800),
        cost_usd=cost,
        stop_reason=stop_reason,
        start_ms=start,
    )


def finish(
    s: Stream,
    *,
    session_id: str,
    user_text: str,
    message: DisplayMessage,
    status: str,
    totals: TurnTotals,
    trace_extra: dict[str, Any],
) -> None:
    s.add(events.MessageCompleted(message=message))
    spans = [
        Span(
            span_id=f"span_{e.step_id}",
            kind=e.kind,
            label=e.label,
            status=e.status,
            start_ms=max(0.0, e.ts - T0_MS - (e.latency_ms or 0.0)),
            latency_ms=e.latency_ms,
            detail=e.detail,
        )
        for e in s.items
        if isinstance(e, events.StepEvent) and e.status != "running"
    ]
    trace = Trace(
        turn_id=s.turn_id,
        session_id=session_id,
        channel=message.channel,
        status=status,  # type: ignore[arg-type]
        started_at=T0,
        ended_at=at(s.clock_ms),
        user_text=user_text,
        assistant_text=message.text,
        spans=spans,
        llm_calls=[e.record for e in s.items if isinstance(e, events.LLMCallEvent)],
        tool_calls=[e.record for e in s.items if isinstance(e, events.ToolFinished)],
        totals=totals,
        **trace_extra,
    )
    s.add(events.TraceEvent(trace=trace))
    s.add(events.TurnCompleted(status=status, totals=totals))  # type: ignore[arg-type]


# --------------------------------------------------------------------------- scenarios


def scenario_policy_answer() -> Stream:
    """Grounded policy answer with citations and a passing verification check."""
    session_id, turn_id, message_id = "sess_demo_policy", "turn_policy_1", "msg_policy_1"
    question = "Can I get a refund three weeks after being charged?"
    s = Stream(turn_id)
    s.add(events.SessionEvent(session_id=session_id, channel=Channel.CHAT), after_ms=0)
    s.add(events.TurnStarted(channel=Channel.CHAT, user_message=user_msg(turn_id, question)))
    s.step("intent", "intent", "Understanding the request", "running")
    s.add(
        events.LLMCallEvent(
            record=llm_record(
                "call_intent",
                "intent",
                "claude-haiku-5-5",
                tokens_in=412,
                tokens_out=38,
                cost=0.0004,
                latency=310,
                start=25,
            )
        ),
        after_ms=310,
    )
    s.step("intent", "intent", "Understanding the request", "done",
           detail="policy_question", latency_ms=312)  # fmt: skip
    s.step("retrieve", "retrieval", "Searching support policies", "running")
    retrieval = RetrievalResult(
        query="refund eligibility three weeks after charge",
        strategy="hybrid-rrf",
        hits=REFUND_CHUNKS,
        confidence=HIGH_CONFIDENCE,
        latency_ms=42.0,
    )
    s.add(events.RetrievalEvent(result=retrieval), after_ms=42)
    s.step("retrieve", "retrieval", "Searching support policies", "done",
           detail="2 passages, high confidence", latency_ms=44)  # fmt: skip
    s.step("gate", "gate", "Checking confidence", "done",
           detail="high confidence: answer from policy", latency_ms=1)  # fmt: skip
    s.step("reason", "reasoning", "Writing the answer", "running")
    answer = (
        "Yes. Pro and Enterprise charges can be refunded in full within 30 days, so three "
        "weeks is inside the window [1]. Duplicate charges are reversed to the original "
        "payment method [2]. If you share the email on your account I can check the charge "
        "and start the refund."
    )
    s.say(message_id, answer)
    s.add(
        events.LLMCallEvent(
            record=llm_record(
                "call_agent_1",
                "agent",
                "claude-sonnet-5-5",
                tokens_in=2650,
                tokens_out=74,
                cost=0.0061,
                latency=1480,
                ttft=420,
                start=420,
            )
        )
    )
    s.step("reason", "reasoning", "Writing the answer", "done", latency_ms=1490)
    s.step("verify", "verification", "Verifying against sources", "running")
    verification = VerificationRecord(verdict="grounded", latency_ms=290)
    s.add(
        events.LLMCallEvent(
            record=llm_record(
                "call_verify",
                "verify",
                "claude-haiku-5-5",
                tokens_in=980,
                tokens_out=41,
                cost=0.0006,
                latency=288,
                start=1930,
            )
        ),
        after_ms=288,
    )
    s.add(events.VerificationEvent(record=verification))
    s.step("verify", "verification", "Verifying against sources", "done",
           detail="grounded", latency_ms=292)  # fmt: skip
    message = DisplayMessage(
        id=message_id,
        role="assistant",
        text=answer,
        channel=Channel.CHAT,
        turn_id=turn_id,
        created_at=at(s.clock_ms),
        citations=[
            Citation(
                n=i + 1, chunk_id=c.chunk_id, doc_id=c.doc_id, title=c.title, section=c.section
            )
            for i, c in enumerate(REFUND_CHUNKS)
        ],
    )
    totals = TurnTotals(
        latency_ms=2260,
        ttft_ms=820,
        input_tokens=4042,
        output_tokens=153,
        cache_read_tokens=5400,
        cost_usd=0.0071,
        llm_calls=3,
        tool_calls=0,
    )
    finish(
        s,
        session_id=session_id,
        user_text=question,
        message=message,
        status="completed",
        totals=totals,
        trace_extra={
            "intent": "policy_question",
            "retrieval": retrieval,
            "verification": verification,
            "prompt": PromptTrace(
                system="You are Nimbus Assist, the support agent for Nimbus Cloud. ...",
                context="Customer: not verified\nRetrieved passages:\n[1] Refund windows ...",
                messages=[],
                tools=["verify_identity", "get_subscription", "get_contract_status"],
            ),
        },
    )
    return s


def scenario_tool_chain() -> Stream:
    """Identity, subscription, contract, tier docs, then a refund proposal awaiting confirmation."""
    session_id, turn_id, message_id = "sess_demo_tools", "turn_tools_1", "msg_tools_1"
    question = "I was charged twice this month. My email is bob@startup.example"
    s = Stream(turn_id)
    s.add(events.SessionEvent(session_id=session_id, channel=Channel.CHAT), after_ms=0)
    s.add(events.TurnStarted(channel=Channel.CHAT, user_message=user_msg(turn_id, question)))
    s.step("intent", "intent", "Understanding the request", "done",
           detail="account_action", latency_ms=298, after_ms=300)  # fmt: skip
    s.step("reason", "reasoning", "Planning next steps", "running")

    def tool(
        call_id: str,
        name: str,
        tool_input: dict[str, Any],
        output: dict[str, Any],
        *,
        progress: list[str],
        latency: float,
        status: str = "ok",
    ) -> None:
        s.step(f"tool:{call_id}", "tool", name, "running")
        s.add(events.ToolStarted(call_id=call_id, name=name, input=tool_input))
        for i, text in enumerate(progress):
            s.add(
                events.ToolProgress(
                    call_id=call_id, name=name, message=text, pct=(i + 1) / (len(progress) + 1)
                ),
                after_ms=latency / (len(progress) + 1),
            )
        record = ToolCallRecord(
            call_id=call_id,
            name=name,
            input=tool_input,
            status=status,  # type: ignore[arg-type]
            output=output,
            latency_ms=latency,
            start_ms=s.clock_ms - latency,
        )
        s.add(events.ToolFinished(record=record), after_ms=latency / (len(progress) + 1))
        s.step(f"tool:{call_id}", "tool", name, "done", latency_ms=latency)

    tool(
        "call_t1",
        "verify_identity",
        {"email": "b***@startup.example"},
        {"verified": True, "customer_id": "cus_bob", "name": "Bob Tran", "level": "email"},
        progress=["Looking up the account", "Matching the email on file"],
        latency=420,
    )
    s.add(events.CustomerUpdated(customer=BOB))
    tool(
        "call_t2",
        "get_subscription",
        {"customer_id": "cus_bob"},
        {
            "tier": "pro",
            "status": "active",
            "seats": 12,
            "recent_charges": [
                {"charge_id": "ch_80011", "amount_usd": 588.0, "date": "2026-01-03"},
                {"charge_id": "ch_80012", "amount_usd": 588.0, "date": "2026-01-03"},
            ],
        },
        progress=["Fetching plan and billing history"],
        latency=380,
    )
    tool(
        "call_t3",
        "get_contract_status",
        {"customer_id": "cus_bob"},
        {"contract": "monthly", "status": "active", "auto_renew": True},
        progress=["Checking contract terms"],
        latency=350,
    )
    bob_full = BOB.model_copy(update={"subscription_status": "active", "contract_status": "active"})
    s.add(events.CustomerUpdated(customer=bob_full))
    tool(
        "call_t4",
        "search_tier_docs",
        {"query": "duplicate charge refund", "tier": "pro"},
        {"passages": 2, "top_section": "Billing corrections"},
        progress=["Searching the Pro tier guide"],
        latency=60,
    )
    action = PendingAction(
        action_id="act_refund_1",
        action="issue_refund",
        params={"customer_id": "cus_bob", "charge_id": "ch_80012", "amount_usd": 588.0},
        summary="Refund the duplicate charge ch_80012 of $588.00 to the card on file",
        proposed_turn=1,
        created_at=at(s.clock_ms),
        expires_at=at(s.clock_ms + 600_000),
    )
    tool(
        "call_t5",
        "execute_action",
        {"action": "issue_refund", "charge_id": "ch_80012"},
        {"action_id": "act_refund_1", "needs_confirmation": True},
        progress=["Checking refund eligibility"],
        latency=240,
        status="needs_confirmation",
    )
    s.add(events.ActionProposed(action=action))
    answer = (
        "Thanks Bob, I found your Pro workspace and I can see two identical charges of "
        "$588.00 on January 3. The second one, ch_80012, is a duplicate and is eligible for "
        "a full refund. Shall I refund $588.00 to the card on file?"
    )
    s.say(message_id, answer)
    s.add(
        events.LLMCallEvent(
            record=llm_record(
                "call_agent_3",
                "agent",
                "claude-sonnet-5-5",
                tokens_in=3900,
                tokens_out=66,
                cost=0.0082,
                latency=1300,
                ttft=390,
                start=2100,
            )
        )
    )
    s.step("reason", "reasoning", "Planning next steps", "done", latency_ms=3300)
    message = DisplayMessage(
        id=message_id,
        role="assistant",
        text=answer,
        channel=Channel.CHAT,
        turn_id=turn_id,
        created_at=at(s.clock_ms),
    )
    totals = TurnTotals(
        latency_ms=3650,
        ttft_ms=2500,
        input_tokens=9800,
        output_tokens=310,
        cache_read_tokens=7200,
        cost_usd=0.0214,
        llm_calls=4,
        tool_calls=5,
    )
    finish(
        s,
        session_id=session_id,
        user_text=question,
        message=message,
        status="completed",
        totals=totals,
        trace_extra={"intent": "account_action"},
    )
    return s


def scenario_fallback_degraded() -> Stream:
    """Primary model times out, the fallback model is rate limited, the turn degrades safely."""
    session_id, turn_id, message_id = "sess_demo_fallback", "turn_fallback_1", "msg_fallback_1"
    question = "How do I rotate my API keys?"
    s = Stream(turn_id)
    s.add(events.SessionEvent(session_id=session_id, channel=Channel.CHAT), after_ms=0)
    s.add(events.TurnStarted(channel=Channel.CHAT, user_message=user_msg(turn_id, question)))
    s.step("reason", "reasoning", "Writing the answer", "running")
    first = FallbackRecord(
        reason="timeout",
        from_target="anthropic/claude-sonnet-5-5",
        to_target="anthropic/claude-haiku-5-5",
        user_notice="The assistant is slow to respond. Trying a backup model.",
    )
    s.add(events.FallbackEvent(record=first), after_ms=8000)
    second = FallbackRecord(
        reason="rate_limit",
        from_target="anthropic/claude-haiku-5-5",
        to_target="degraded",
        user_notice="Our AI service is busy. Showing the closest policy passage instead.",
    )
    s.add(events.FallbackEvent(record=second), after_ms=2500)
    s.step("reason", "reasoning", "Writing the answer", "error",
           detail="all models unavailable", latency_ms=10500)  # fmt: skip
    s.step("fallback", "fallback", "Answering in degraded mode", "done", latency_ms=3)
    answer = (
        "I am having trouble reaching our AI service right now, so here is the most relevant "
        "passage from our policies: API keys can be rotated from Settings, Security, API "
        "keys. The old key keeps working for 24 hours. I can also open a ticket so a "
        "specialist follows up."
    )
    s.say(message_id, answer, chunk=400)
    message = DisplayMessage(
        id=message_id,
        role="assistant",
        text=answer,
        channel=Channel.CHAT,
        turn_id=turn_id,
        created_at=at(s.clock_ms),
    )
    totals = TurnTotals(latency_ms=10600, cost_usd=0.0, llm_calls=0, tool_calls=0)
    finish(
        s,
        session_id=session_id,
        user_text=question,
        message=message,
        status="completed",
        totals=totals,
        trace_extra={"fallbacks": [first, second]},
    )
    return s


def scenario_out_of_scope() -> Stream:
    """Out of scope question is declined by the guardrail before the agent model runs."""
    session_id, turn_id, message_id = "sess_demo_scope", "turn_scope_1", "msg_scope_1"
    question = "What is the weather in Phoenix today?"
    s = Stream(turn_id)
    s.add(events.SessionEvent(session_id=session_id, channel=Channel.CHAT), after_ms=0)
    s.add(events.TurnStarted(channel=Channel.CHAT, user_message=user_msg(turn_id, question)))
    s.step("intent", "intent", "Understanding the request", "done",
           detail="out_of_scope", latency_ms=280, after_ms=285)  # fmt: skip
    guardrail = GuardrailRecord(
        kind="out_of_scope",
        outcome="declined",
        detail="Weather is not a Nimbus Cloud support topic",
    )
    s.add(events.GuardrailEvent(record=guardrail))
    s.step("gate", "gate", "Checking scope", "done", detail="declined: out of scope", latency_ms=1)
    answer = (
        "I can only help with Nimbus Cloud questions such as billing, plans, security, and "
        "your account. Is there anything like that I can help with?"
    )
    s.say(message_id, answer, chunk=400)
    message = DisplayMessage(
        id=message_id,
        role="assistant",
        text=answer,
        channel=Channel.CHAT,
        turn_id=turn_id,
        created_at=at(s.clock_ms),
    )
    totals = TurnTotals(
        latency_ms=330, ttft_ms=320, input_tokens=405, output_tokens=30, cost_usd=0.0004,
        llm_calls=1,
    )  # fmt: skip
    finish(
        s,
        session_id=session_id,
        user_text=question,
        message=message,
        status="declined",
        totals=totals,
        trace_extra={"intent": "out_of_scope", "guardrails": [guardrail]},
    )
    return s


SCENARIOS = {
    "policy_answer": scenario_policy_answer,
    "tool_chain": scenario_tool_chain,
    "fallback_degraded": scenario_fallback_degraded,
    "out_of_scope": scenario_out_of_scope,
}


def render_all() -> dict[str, str]:
    """Return {relative path: file content} for every generated artifact."""
    files = {"events.schema.json": json.dumps(build_schema(), indent=2) + "\n"}
    for name, build in SCENARIOS.items():
        files[f"fixtures/{name}.jsonl"] = build().dump()
    return files


def main() -> None:
    for rel, content in render_all().items():
        path = OUT_DIR / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"wrote {path.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
