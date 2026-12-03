"""Decision rules of the offline mock model.

A rule is a function from a `RequestView` to a `MockReply`, or None when it does not
apply. The provider asks the rules in order and the first reply wins, so a rule only has
to recognise its own situation. To change the mock's behaviour, pass your own list:

    MockProvider(rules=[my_rule, *DEFAULT_RULES])

The default rules walk the same path the real agent is prompted to take: verify the
customer, load the account, look up tier guidance, propose an action, wait for the
confirmation, and answer policy questions from the retrieved passages with citations.
They are keyword heuristics, deliberately simple, and meant to be tuned against the real
prompts.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .view import Passage, RequestView, ToolOutcome


@dataclass(frozen=True)
class MockToolCall:
    name: str
    input: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MockReply:
    """What the mock model answers: text, tool calls, or both."""

    text: str = ""
    tool_calls: tuple[MockToolCall, ...] = ()


Rule = Callable[[RequestView], MockReply | None]


def say(text: str) -> MockReply:
    return MockReply(text=text)


def call(*tool_calls: MockToolCall) -> MockReply:
    return MockReply(tool_calls=tool_calls)


# ---------------------------------------------------------------------- reading the customer

# Checked in order: the first matching action wins.
_ACTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "issue_refund",
        re.compile(
            r"refund|money back|reimburse|"
            r"(?:charged|billed|paid|charge[sd]?) (?:me )?(?:twice|two times|double)|"
            r"double[- ]charged?|duplicate (?:charge|payment)|overcharged"
        ),
    ),
    ("extend_trial", re.compile(r"\btrial\b")),
    ("rotate_api_key", re.compile(r"\bapi[- ]?(?:key|token)s?\b")),
    ("reset_password", re.compile(r"\bpassword\b")),
    ("unlock_account", re.compile(r"lock(?:ed)?[- ]?out|\bunlock|\blocked\b")),
    ("cancel_subscription", re.compile(r"\bcancel")),
    (
        "change_plan",
        re.compile(
            r"\b(?:upgrade|downgrade)|switch (?:me |us )?to|"
            r"change (?:my |our )?(?:plan|subscription)|move (?:me |us )?to"
        ),
    ),
)
# A request about the customer's own account, as opposed to a question about policy.
_ASKS_FOR_SOMETHING = re.compile(
    r"\b(?:please|can you|could you|would you|will you|help me|go ahead|"
    r"i (?:want|need|wish|would like|was|am|have|had|got|forgot|lost|cannot|can't|can not)|"
    r"i'd like|i'm|i've|we (?:want|need|were|are|have))\b|"
    r"\b(?:my|our)\b.*\b(?:is|was|got|has|have|been)\b"
)
_IS_A_QUESTION = re.compile(
    r"^\W*(?:how|what|when|where|why|which|who|is|are|do|does|can|could|am|will|would|should)\b"
)
_ACCOUNT_QUESTION = re.compile(
    r"\b(?:my|our)\s+(?:current\s+)?(?:plan|subscription|contract|account|invoices?|"
    r"bill(?:ing)?|renewal|seats?|tier|charges?|payments?)\b|\bam i on\b|\bare we on\b"
)
_HANDOFF = re.compile(
    r"\b(?:human|real person|representative|live agent|supervisor|manager|escalate|"
    r"(?:speak|talk) (?:to|with) (?:an? |some)?(?:agent|person|one|body))\b"
)
_YES = re.compile(
    r"^\W*(?:yes|yep|yeah|yup|sure|ok|okay|confirm(?:ed)?|go ahead|do it|please do|"
    r"proceed|approved?|correct|sounds good|that's right)\b"
)
_NO = re.compile(r"^\W*(?:no|nope|cancel|stop|don't|do not|never ?mind|not now)\b")
_GREETING = re.compile(r"^\W*(?:hi|hello|hey|good (?:morning|afternoon|evening))\b")
_THANKS = re.compile(r"\b(?:thanks|thank you|cheers)\b")
_DECLINE_MAX_WORDS = 4


def action_requested(text: str) -> str | None:
    """The account action the customer is asking for, if the message reads as a request."""
    lowered = text.lower()
    for action, pattern in _ACTIONS:
        if pattern.search(lowered):
            is_request = _ASKS_FOR_SOMETHING.search(lowered) or not _IS_A_QUESTION.match(lowered)
            return action if is_request else None
    return None


def asks_about_account(text: str) -> bool:
    return _ACCOUNT_QUESTION.search(text.lower()) is not None


def topic_of(view: RequestView) -> str:
    """The message that says what the customer wants.

    Usually the current one. When the current message only answers a question the agent
    asked (an email, PIN digits), the request itself is in an earlier message.
    """
    current = view.user_text
    if action_requested(current) or asks_about_account(current):
        return current
    if view.email_given or view.pin_given:
        for text in reversed(view.earlier_user_texts):
            if action_requested(text) or asks_about_account(text):
                return text
    return current


# ---------------------------------------------------------------------- reacting to tool results


def explain_tool_trouble(view: RequestView) -> MockReply | None:
    """A tool failed or refused: say so, and offer to retry or escalate."""
    for outcome in view.fresh:
        message = outcome.error.get("message") or "an internal error"
        if outcome.failed:
            return say(
                f"I could not complete that step because {outcome.name} failed: {message}. "
                "I can try again, or hand this to a human agent. Which would you prefer?"
            )
        if outcome.denied:
            code = outcome.error.get("code")
            if code == "NOT_VERIFIED":
                return say(
                    "I need to verify your identity before I can do that. "
                    "What is the email address on the account?"
                )
            if code == "PIN_REQUIRED":
                return say(
                    "For your security I need the last two digits of your support PIN "
                    "before I can make that change."
                )
            return say(
                f"I am not able to do that: {message}. "
                "I can hand this to a human agent if you would like."
            )
    return None


def report_action(view: RequestView) -> MockReply | None:
    """An action was proposed or executed in this turn: ask for confirmation or confirm it."""
    outcome = view.result_of("execute_action")
    if outcome is None:
        return None
    if outcome.needs_confirmation:
        summary = outcome.data.get("summary")
        plan = summary if isinstance(summary, str) and summary else _plan(outcome.input)
        return say(f"Here is what I will do: {plan}. Shall I go ahead?")
    return say(f"Done: {_plan(outcome.input)}. Is there anything else I can help with?")


def report_escalation(view: RequestView) -> MockReply | None:
    outcome = view.result_of("escalate_to_human")
    if outcome is None:
        return None
    ticket = outcome.data.get("ticket_id")
    reference = f" Your ticket is {ticket}." if isinstance(ticket, str) and ticket else ""
    return say(
        f"I have handed this to our support team.{reference} "
        "A human agent will pick it up from here."
    )


def report_failed_verification(view: RequestView) -> MockReply | None:
    """Verification ran in this turn and nobody was identified."""
    if view.result_of("verify_identity") is None or view.customer_id is not None:
        return None
    return say(
        "I could not verify an account with those details. "
        "Please check the email address, or I can hand this to a human agent."
    )


# ---------------------------------------------------------------------- starting tool calls


def request_human(view: RequestView) -> MockReply | None:
    if not _HANDOFF.search(view.user_text.lower()):
        return None
    if not view.offers("escalate_to_human") or view.called("escalate_to_human"):
        return None
    tool_input: dict[str, Any] = {
        "reason": "The customer asked to speak to a human agent",
        "summary": view.user_text[:300],
    }
    if view.accepts("escalate_to_human", "priority"):
        tool_input["priority"] = "normal"
    if view.accepts("escalate_to_human", "category"):
        tool_input["category"] = _category(view.user_text)
    return call(MockToolCall("escalate_to_human", tool_input))


def confirm_pending_action(view: RequestView) -> MockReply | None:
    """The customer answers a proposal from an earlier turn: repeat the call, or drop it."""
    proposed = next((o for o in reversed(view.history) if o.name == "execute_action"), None)
    if proposed is None or not proposed.needs_confirmation or view.called("execute_action"):
        return None
    text = view.user_text.lower()
    if _YES.match(text) and view.offers("execute_action"):
        return call(MockToolCall("execute_action", dict(proposed.input)))
    if _NO.match(text) and len(text.split()) <= _DECLINE_MAX_WORDS:
        return say("Okay, I have not changed anything. Is there anything else I can help with?")
    return None


def verify_identity(view: RequestView) -> MockReply | None:
    """An email with nobody verified, or PIN digits for the step-up: verify."""
    if not view.offers("verify_identity") or view.called("verify_identity"):
        return None
    if view.pin_given and view.known_email:
        return call(
            MockToolCall(
                "verify_identity", {"email": view.known_email, "pin_last2": view.pin_given}
            )
        )
    if view.email_given and view.customer_id is None:
        return call(MockToolCall("verify_identity", {"email": view.email_given}))
    return None


def ask_for_identity(view: RequestView) -> MockReply | None:
    """Account work for a customer nobody has verified yet."""
    topic = topic_of(view)
    if view.customer_id is not None:
        return None
    if not action_requested(topic) and not asks_about_account(topic):
        return None
    return say(
        "I can help with that. First I need to verify your identity: "
        "what is the email address on the account?"
    )


def load_account(view: RequestView) -> MockReply | None:
    """A verified customer asks about the account: fetch subscription and contract."""
    topic = topic_of(view)
    if view.customer_id is None:
        return None
    if not action_requested(topic) and not asks_about_account(topic):
        return None
    missing = [
        MockToolCall(name, {"customer_id": view.customer_id})
        for name in ("get_subscription", "get_contract_status")
        if view.offers(name) and view.latest(name) is None and not view.called(name)
    ]
    return call(*missing) if missing else None


def look_up_guidance(view: RequestView) -> MockReply | None:
    """Before proposing an action, read what the customer's tier allows."""
    action = action_requested(topic_of(view))
    if action is None or view.customer_id is None:
        return None
    if not view.offers("search_tier_docs") or view.called("search_tier_docs"):
        return None
    tool_input: dict[str, Any] = {"query": _GUIDANCE_QUERIES[action]}
    if view.tier and view.accepts("search_tier_docs", "tier"):
        tool_input["tier"] = view.tier
    return call(MockToolCall("search_tier_docs", tool_input))


def propose_action(view: RequestView) -> MockReply | None:
    topic = topic_of(view)
    action = action_requested(topic)
    if action is None or view.customer_id is None:
        return None
    if not view.offers("execute_action") or view.called("execute_action"):
        return None
    params: dict[str, Any] = {}
    if action == "issue_refund":
        charge_id = _charge_to_refund(view)
        if charge_id is None:
            return say(
                "I could not find a charge to refund on your account. Which charge is this about?"
            )
        params = {"charge_id": charge_id, "reason": "Duplicate charge reported by the customer"}
    elif action == "change_plan":
        lowered = topic.lower()
        params = {"target_tier": "free" if re.search(r"\bfree\b|downgrade", lowered) else "pro"}
        if re.search(r"\bannual|\byearly", lowered):
            params["billing_cycle"] = "annual"
        elif "monthly" in lowered:
            params["billing_cycle"] = "monthly"
    elif action == "cancel_subscription":
        params = {"reason": topic[:200]}
    return call(
        MockToolCall(
            "execute_action",
            {"action": action, "customer_id": view.customer_id, "params": params},
        )
    )


# ---------------------------------------------------------------------- answering in words


def summarize_account(view: RequestView) -> MockReply | None:
    if view.customer_id is None or not asks_about_account(topic_of(view)):
        return None
    parts = [
        f"{label}: {_describe(outcome.data)}"
        for label, name in (
            ("Subscription", "get_subscription"),
            ("Contract", "get_contract_status"),
        )
        if (outcome := view.latest(name)) is not None and _describe(outcome.data)
    ]
    if not parts:
        return None
    return say("Here is what I see on your account. " + ". ".join(parts) + ".")


def answer_from_passages(view: RequestView) -> MockReply | None:
    """Policy questions: quote the most relevant sentences with [n] citation markers."""
    quotes = _best_sentences(view.user_text, view.passages, limit=2)
    if not quotes:
        return None
    if view.voice:  # spoken answers carry no citation markers
        return say("Here is what our policy says. " + " ".join(text for _, text in quotes))
    return say("Here is what our policy says: " + " ".join(f"{text} [{n}]" for n, text in quotes))


def small_talk(view: RequestView) -> MockReply:
    """Nothing else applied. Always answers, so it must stay last."""
    text = view.user_text.lower()
    if view.result_of("verify_identity") is not None and view.customer_id is not None:
        name = f" {view.customer_name.split()[0]}" if view.customer_name else ""
        return say(f"Thanks{name}, you are verified. How can I help you today?")
    if _GREETING.match(text):
        return say(
            "Hello, I am the Nimbus support assistant. I can answer questions about plans, "
            "billing, and policies, and help with your account. What can I do for you?"
        )
    if _THANKS.search(text):
        return say("You are welcome. Is there anything else I can help with?")
    return say(
        "I could not find that in our support policies. Could you tell me a bit more about "
        "what you need? If it is about your account, include the email address on it."
    )


DEFAULT_RULES: tuple[Rule, ...] = (
    explain_tool_trouble,
    report_action,
    report_escalation,
    request_human,
    confirm_pending_action,
    verify_identity,
    report_failed_verification,
    ask_for_identity,
    load_account,
    look_up_guidance,
    propose_action,
    summarize_account,
    answer_from_passages,
    small_talk,
)


# ---------------------------------------------------------------------- helpers

_GUIDANCE_QUERIES = {
    "issue_refund": "duplicate charge refund",
    "extend_trial": "trial extension",
    "change_plan": "changing plans",
    "cancel_subscription": "cancellation policy",
    "reset_password": "password reset",
    "rotate_api_key": "API key rotation",
    "unlock_account": "account lockout",
}
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "so",
        "that",
        "the",
        "their",
        "there",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
    ]
)
_WORD = re.compile(r"[a-z0-9]+")
_MAX_DESCRIBED_FIELDS = 6


def _plan(tool_input: dict[str, Any]) -> str:
    """One sentence fragment for an execute_action input."""
    action = tool_input.get("action")
    params = tool_input.get("params")
    params = params if isinstance(params, dict) else {}
    if action == "issue_refund":
        return f"refund charge {params.get('charge_id', 'in question')} to the card on file"
    if action == "change_plan":
        cycle = f", billed {params['billing_cycle']}" if params.get("billing_cycle") else ""
        return f"switch your plan to {params.get('target_tier', 'the new tier')}{cycle}"
    return {
        "extend_trial": "extend your trial",
        "cancel_subscription": "cancel your subscription",
        "reset_password": "send a password reset link to the email on file",
        "rotate_api_key": "rotate your API key",
        "unlock_account": "unlock your account",
    }.get(str(action), f"run {action}")


def _category(text: str) -> str:
    lowered = text.lower()
    if re.search(r"refund|charge|invoice|bill|payment", lowered):
        return "billing"
    if re.search(r"password|locked|api key|pin|security|hack", lowered):
        return "security"
    if re.search(r"plan|subscription|cancel|trial|contract|upgrade", lowered):
        return "account"
    return "technical"


def _charge_to_refund(view: RequestView) -> str | None:
    """The duplicate charge in the subscription data, else the most recent charge."""
    subscription = view.latest("get_subscription")
    charges = _charges(subscription) if subscription else []
    flagged = next(
        (c for c in charges if c.get("duplicate") is True or "duplicate" in str(c).lower()), None
    )
    if flagged is not None:
        return str(flagged["charge_id"])
    seen: set[tuple[Any, Any]] = set()
    for charge in charges:
        key = (charge.get("amount_usd", charge.get("amount")), charge.get("date"))
        if key != (None, None) and key in seen:
            return str(charge["charge_id"])  # same amount on the same day as an earlier one
        seen.add(key)
    return str(charges[-1]["charge_id"]) if charges else None


def _charges(outcome: ToolOutcome) -> list[dict[str, Any]]:
    """Every dict with a charge_id found in a tool result, in document order."""
    found: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if "charge_id" in value:
                found.append(value)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(outcome.data)
    return found


def _describe(data: dict[str, Any]) -> str:
    """Scalar fields of a tool result as short prose, whatever its exact shape."""
    parts: list[str] = []
    for key, value in data.items():
        label = key.replace("_", " ")
        if isinstance(value, bool):
            parts.append(f"{label} {'yes' if value else 'no'}")
        elif isinstance(value, str | int | float):
            parts.append(f"{label} {value}")
        elif isinstance(value, list) and value:
            parts.append(f"{len(value)} {label}")
    return ", ".join(parts[:_MAX_DESCRIBED_FIELDS])


def _best_sentences(question: str, passages: list[Passage], *, limit: int) -> list[tuple[int, str]]:
    """The sentences that share the most words with the question, in passage order."""
    wanted = _keywords(question)
    candidates = [
        (len(wanted & _keywords(sentence)), position, passage.n, sentence)
        for position, (passage, sentence) in enumerate(
            (passage, sentence) for passage in passages for sentence in passage.sentences
        )
    ]
    if not candidates:
        return []
    ranked = sorted(candidates, key=lambda item: (-item[0], item[1]))[:limit]
    # With no overlap at all, fall back to the top passage's opening.
    positive = [item for item in ranked if item[0] > 0]
    ranked = positive or ranked[:1]
    return [(n, sentence) for _, _, n, sentence in sorted(ranked, key=lambda item: item[1])]


def _keywords(text: str) -> set[str]:
    words = (word.rstrip("s") for word in _WORD.findall(text.lower()))
    return {word for word in words if len(word) > 2 and word not in _STOPWORDS}
