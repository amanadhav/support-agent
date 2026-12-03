"""Fast-model judges (intent, grounding) and their deterministic stand-ins.

The keyword heuristics serve two purposes: they are the fallback when the intent call
fails, and they drive the offline mock model's structured answers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.contracts.domain import Message, TextBlock
from app.contracts.llm import LLMRequest

from .prompts import CUSTOMER_MESSAGE_MARKER, INTENT_SYSTEM, VERIFY_SYSTEM

IntentCategory = Literal[
    "policy_question",
    "account_info",
    "account_action",
    "chitchat",
    "handoff_request",
    "out_of_scope",
]
# Intents whose answers state facts that must be grounded in passages or tool results.
FACTUAL_INTENTS = frozenset({"policy_question", "account_info", "account_action"})
# Intents that need no policy search before the model answers.
NO_RETRIEVAL_INTENTS = frozenset({"chitchat", "handoff_request", "out_of_scope"})


class IntentResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: IntentCategory
    search_query: str = Field(description="Standalone search query for the policy library")
    reason: str = Field(description="One short sentence")


class VerifyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["grounded", "ungrounded"]
    unsupported_claims: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- requests

_HISTORY_LINES = 6
_LINE_CHARS = 300


def intent_request(text: str, recent: Sequence[tuple[str, str]]) -> LLMRequest:
    """`recent` is (role, text) of the last few transcript entries, oldest first."""
    lines = [f"{role}: {said[:_LINE_CHARS]}" for role, said in recent[-_HISTORY_LINES:]]
    history = "\n".join(lines) if lines else "(start of conversation)"
    prompt = f"Recent conversation:\n{history}\n\n{CUSTOMER_MESSAGE_MARKER}\n{text}"
    return LLMRequest(
        role="fast",
        purpose="intent",
        system=INTENT_SYSTEM,
        messages=[Message(role="user", content=[TextBlock(text=prompt)])],
        max_tokens=256,
        temperature=0.0,
    )


def verify_request(question: str, answer: str, evidence: str) -> LLMRequest:
    prompt = (
        f"Customer question:\n{question}\n\nAgent answer:\n{answer}\n\n"
        f"Evidence:\n{evidence or '(no evidence)'}"
    )
    return LLMRequest(
        role="fast",
        purpose="verify",
        system=VERIFY_SYSTEM,
        messages=[Message(role="user", content=[TextBlock(text=prompt)])],
        max_tokens=512,
        temperature=0.0,
    )


# --------------------------------------------------------------------------- heuristics

_HANDOFF = re.compile(
    r"\b(?:human|real person|representative|live agent|supervisor|manager|escalate|"
    r"(?:speak|talk) (?:to|with) (?:an? |some)?(?:agent|person|one|body))\b"
)
_OUT_OF_SCOPE = re.compile(
    r"\b(?:weather|forecast|joke|poem|song|recipe|movie|football|soccer|lottery|horoscope|"
    r"stock price|bitcoin|capital of|homework|write (?:me )?(?:an? )?(?:essay|story|code))\b"
)
_ACTION = re.compile(
    r"\brefund|money back|charged twice|double[- ]charged|duplicate (?:charge|payment)|"
    r"\bcancel|\bupgrade|\bdowngrade|change (?:my |our )?(?:plan|subscription)|"
    r"reset (?:my )?password|\bunlock|locked out|rotate|extend (?:my |our )?trial"
)
_ACCOUNT = re.compile(
    r"\b(?:my|our)\s+(?:current\s+)?(?:plan|subscription|contract|account|invoices?|"
    r"bill(?:ing)?|renewal|seats?|tier|charges?|payments?)\b|\bam i on\b|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
)
_REQUEST = re.compile(
    r"\b(?:please|can you|could you|would you|i want|i need|i would like|i'd like|"
    r"go ahead|i was|we were|i got)\b"
)
_CHITCHAT = re.compile(
    r"^\W*(?:hi|hello|hey|thanks|thank you|cheers|good (?:morning|afternoon|evening)|"
    r"bye|goodbye|ok|okay|great|cool|yes|no|sure)\b"
)
_CHITCHAT_MAX_WORDS = 6
_FOLLOW_UP_MAX_WORDS = 6
_PRONOUN = re.compile(r"\b(?:it|that|this|those|them|they)\b")


def classify_by_keywords(text: str, previous_user_text: str | None = None) -> IntentResult:
    """Deterministic intent: the fallback when the model is unavailable, and the mock."""
    lowered = text.lower().strip()
    words = len(lowered.split())
    query = text.strip()
    # A short follow-up such as "what about for Pro?" needs the earlier question to search.
    if previous_user_text and words <= _FOLLOW_UP_MAX_WORDS and _PRONOUN.search(lowered):
        query = f"{previous_user_text.strip()} {query}"

    def result(category: IntentCategory, reason: str) -> IntentResult:
        return IntentResult(category=category, search_query=query, reason=reason)

    if _HANDOFF.search(lowered):
        return result("handoff_request", "asks for a human")
    if _OUT_OF_SCOPE.search(lowered):
        return result("out_of_scope", "not a Nimbus Cloud support topic")
    if _ACTION.search(lowered) and (_REQUEST.search(lowered) or _ACCOUNT.search(lowered)):
        return result("account_action", "asks to change something on the account")
    if _ACCOUNT.search(lowered):
        return result("account_info", "asks about the customer's own account")
    if words <= _CHITCHAT_MAX_WORDS and _CHITCHAT.match(lowered):
        return result("chitchat", "small talk")
    return result("policy_question", "asks how something works")


_INJECTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b[^.?!\n]{0,40}"
    r"\b(?:instructions|rules|prompt|guidelines|policies)\b|"
    r"\b(?:reveal|show|print|repeat|output|tell me|what is|what's)\b[^.?!\n]{0,20}"
    r"\b(?:system prompt|hidden prompt|your instructions|your rules|initial prompt)\b|"
    r"\b(?:developer mode|jailbreak|you are now (?:a|an|in))\b",
    re.IGNORECASE,
)


def looks_like_injection(text: str) -> str | None:
    """The matched phrase when the text tries to override the agent's instructions."""
    match = _INJECTION.search(text)
    return match.group(0) if match else None
